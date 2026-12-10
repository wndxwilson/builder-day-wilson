"""Hosted Brickshift website. One process owns the live worlds."""
from contextlib import asynccontextmanager
import json
import os
from tempfile import TemporaryFile
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from sim.engine import COMPILED
from sim.server import ROOT, Station
from sim.store import FORMATS, Problem, Store, GUEST_SESSION_SECONDS, configured_database


def create_app(database=None, secure_cookie=None):
    secure = os.getenv('COOKIE_SECURE','true').lower() == 'true' if secure_cookie is None else secure_cookie

    @asynccontextmanager
    async def lifespan(app):
        store = await run_in_threadpool(Store, database or configured_database())
        try:
            app.state.station = await run_in_threadpool(Station, store, int(os.getenv('WORKCELL_CAPACITY', '3')))
            try:
                yield
            finally:
                await run_in_threadpool(app.state.station.close)
        finally:
            await run_in_threadpool(store.close)

    app = FastAPI(title='Brickshift', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({'error':str(exc)},status_code=exc.status)

    @app.middleware('http')
    async def headers(request, call_next):
        if request.method == 'POST':
            origin = request.headers.get('origin')
            if origin and urlsplit(origin).netloc != request.headers.get('host'):
                return JSONResponse({'error':'Open the game on its own website.'},status_code=403)
            if request.headers.get('content-type','').split(';')[0] != 'application/json':
                return JSONResponse({'error':'Send JSON controls.'},status_code=415)
            try:
                size = int(request.headers.get('content-length','-1'))
            except ValueError:
                size = -1
            limit = 131072 if request.url.path == '/api/step' else 4096
            if not 0 < size <= limit:
                return JSONResponse({'error':'Invalid request size.'},status_code=413)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        if request.url.path.startswith('/api/') and request.url.path not in ('/api/model','/api/tutorial'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def operator(request, required=True):
        token = request.cookies.get('bsid','')
        user = request.app.state.station.store.operator(token) if token else None
        if required and not user:
            raise Problem(401,'Start a run in this browser to continue.')
        return user

    @app.get('/healthz')
    def health(request: Request):
        with request.app.state.station.store.db() as db:
            db.execute('SELECT id FROM episodes LIMIT 1')
        return {'status':'ready'}

    @app.get('/api/model')
    def model():
        return FileResponse(COMPILED/'model.json.gz',media_type='application/json',
                        headers={'Content-Encoding':'gzip','Cache-Control':'public, max-age=600'})

    @app.get('/api/tutorial')
    def tutorial():
        return FileResponse(COMPILED/'tutorial.json.gz',media_type='application/json',
                            headers={'Content-Encoding':'gzip'})

    @app.get('/api/dashboard')
    def dashboard(request: Request):
        user = operator(request,False)
        return dict(user=user,**request.app.state.station.store.standings(user['id'] if user else None))

    @app.post('/api/run')
    def run(request: Request, payload: dict, response: Response):
        station = request.app.state.station
        world, user, guest_token = station.get_run(operator(request, False), payload.get('restart') is True,
                                                  payload.get('run'))
        if guest_token:
            response.set_cookie('bsid',guest_token,max_age=GUEST_SESSION_SECONDS,
                                secure=secure,httponly=True,samesite='strict')
        with world.lock:
            return dict(user=user, control_websocket=True, **world.response())

    @app.post('/api/step')
    def step(request: Request, payload: dict):
        station = request.app.state.station
        return station.step(operator(request), payload)

    @app.websocket('/api/control')
    async def control(socket: WebSocket):
        origin = socket.headers.get('origin','')
        if urlsplit(origin).netloc != socket.headers.get('host'):
            await socket.close(code=1008)
            return
        token = socket.cookies.get('bsid','')
        station = socket.app.state.station
        user = await run_in_threadpool(station.store.operator,token) if token else None
        if not user:
            await socket.close(code=1008)
            return
        checked = time.monotonic()
        await socket.accept()
        try:
            while True:
                raw = await socket.receive_text()
                if len(raw)>131072:
                    await socket.close(code=1009)
                    return
                if time.monotonic()-checked >= 10:
                    if not await run_in_threadpool(station.store.operator,token):
                        await socket.close(code=1008)
                        return
                    checked = time.monotonic()
                try:
                    data = json.loads(raw)
                    if not isinstance(data,dict):
                        raise ValueError
                    result = await run_in_threadpool(station.step, user, data)
                    await socket.send_json(result)
                except (ValueError,TypeError):
                    await socket.send_json({'error':'Invalid control frame.','status':400})
                except Problem as exc:
                    await socket.send_json({'error':str(exc),'status':exc.status})
        except WebSocketDisconnect:
            return

    @app.get('/api/episode/{episode}')
    def episode(request: Request, episode: str):
        data = request.app.state.station.store.download(operator(request)['id'],episode)
        return Response(data,media_type='application/json',headers={
            'Content-Encoding':'gzip', 'Content-Disposition':f'attachment; filename="brickshift-{episode}.json"'})

    def file_download(write, filename, media_type):
        output = TemporaryFile()
        try:
            write(output)
            output.seek(0)
            return StreamingResponse(iter(lambda: output.read(64 * 1024), b''), media_type=media_type,
                                     headers={'Content-Disposition': f'attachment; filename="{filename}"'},
                                     background=BackgroundTask(output.close))
        except BaseException:
            output.close()
            raise

    @app.get('/api/episode/{episode}/{kind}')
    def artifact(request: Request, episode: str, kind: str):
        if kind not in FORMATS:
            raise Problem(404, 'Unknown recording format.')
        user = operator(request)['id']
        store = request.app.state.station.store
        return file_download(lambda out: store.copy_artifact(user, episode, kind, out),
                             f'brickshift-{episode}.{kind}', FORMATS[kind])

    @app.get('/api/dataset')
    def dataset(request: Request):
        user = operator(request)['id']
        store = request.app.state.station.store
        return file_download(lambda out: store.export(out, user), 'brickshift-demos.zip', 'application/zip')

    app.mount('/',StaticFiles(directory=ROOT/'web',html=True),name='playroom')
    return app


app = create_app()

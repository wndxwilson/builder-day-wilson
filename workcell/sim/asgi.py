"""Hosted Brickshift website. One process owns live worlds. SQLite stores accounts and recordings."""
from collections import deque
from contextlib import asynccontextmanager
import json
import os
from threading import Lock
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from sim.server import ROOT, Station
from sim.members import session
from sim.store import Problem, Store, GUEST_SESSION_SECONDS, configured_database


def contributions_enabled():
    return all(os.getenv(name) for name in ('SUPABASE_URL','SUPABASE_PUBLISHABLE_KEY','SUPABASE_SECRET_KEY'))


def create_app(database=None, secure_cookie=None):
    secure = os.getenv('COOKIE_SECURE','true').lower() == 'true' if secure_cookie is None else secure_cookie

    attempts, lock = {}, Lock()

    @asynccontextmanager
    async def lifespan(app):
        store = await run_in_threadpool(Store, database or configured_database())
        app.state.station = await run_in_threadpool(Station, store, int(os.getenv('WORKCELL_CAPACITY', '3')))
        if contributions_enabled():
            app.state.station.hz = 30
        yield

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
            if not 0 < size <= 4096:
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
            raise Problem(401,'Allow site cookies and start a new run to continue.')
        return user

    @app.get('/account.html')
    def legacy_account():
        return RedirectResponse('/#account')

    @app.get('/healthz')
    def health(request: Request):
        with request.app.state.station.store.db() as db:
            db.execute('SELECT 1')
        return {'status':'ready'}

    @app.get('/api/model')
    def model(request: Request):
        return Response(request.app.state.station.model,media_type='application/json',
                        headers={'Content-Encoding':'gzip','Cache-Control':'public, max-age=600'})

    @app.get('/api/contributions/config')
    def contributions_config():
        url = os.getenv('SUPABASE_URL')
        key = os.getenv('SUPABASE_PUBLISHABLE_KEY')
        if not contributions_enabled():
            raise Problem(404,'Contributions are not configured.')
        return {'url':url,'key':key}

    @app.post('/api/contributions/queue')
    def queue_contribution(request: Request, payload: dict):
        if not contributions_enabled():
            raise Problem(404,'Contributions are not configured.')
        from sim.contributions import queue_recording
        local_user = operator(request)
        return queue_recording(request.app.state.station.store, local_user['id'], payload.get('run'),
                               request.headers.get('Authorization',''))

    @app.get('/api/tutorial')
    def tutorial():
        return FileResponse(ROOT/'web/tutorial.json.gz',media_type='application/json',
                            headers={'Content-Encoding':'gzip'})

    @app.get('/api/dashboard')
    def dashboard(request: Request):
        user = operator(request,False)
        return dict(user=user,account_login=True,contributions=contributions_enabled(),**request.app.state.station.store.standings(user['id'] if user else None))

    @app.post('/api/signup')
    @app.post('/api/login')
    def member(request: Request, payload: dict, response: Response):
        address = request.client.host if request.client else 'local'
        now = time.monotonic()
        with lock:
            if len(attempts)>1000:
                for key in [key for key,times in attempts.items() if times[-1]<now-60]:
                    del attempts[key]
            times = attempts.setdefault(address,deque())
            while times and times[0]<now-60:
                times.popleft()
            if len(times)>=12:
                raise Problem(429,'Too many account attempts. Try again in one minute.')
            times.append(now)
        store = request.app.state.station.store
        token = session(store,payload.get('handle'),payload.get('password'),request.url.path.endswith('/signup'),
                        request.cookies.get('bsid',''))
        response.set_cookie('bsid',token,max_age=604800,secure=secure,httponly=True,samesite='strict')
        return store.operator(token)

    @app.post('/api/logout')
    def logout(request: Request, response: Response):
        store = request.app.state.station.store
        with store.db() as db:
            db.execute('DELETE FROM sessions WHERE token=?',(store.key(request.cookies.get('bsid','')),))
        response.delete_cookie('bsid',secure=secure,httponly=True,samesite='strict')
        return {}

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
                if len(raw)>4096:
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
            'Content-Disposition':f'attachment; filename="brickshift-{episode}.json"'})

    @app.get('/api/dataset')
    def dataset(request: Request):
        data = request.app.state.station.store.export(operator(request)['id'])
        return Response(data,media_type='application/zip',headers={
            'Content-Disposition':'attachment; filename="brickshift-demos.zip"'})

    app.mount('/',StaticFiles(directory=ROOT/'web',html=True),name='playroom')
    return app


app = create_app()

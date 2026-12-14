"""Hosted Brickshift website. Browser simulation and completed recording ingestion."""
from contextlib import asynccontextmanager
import asyncio
import logging
import os
import time
from tempfile import TemporaryFile
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from sim.recording import ASSETS, MAX_UPLOAD, ROOT, ticket, verify_and_save
from sim.store import FORMATS, Problem, Store, GUEST_SESSION_SECONDS, configured_database
from sim.storage import check_storage, cleanup_recordings


def create_app(database=None, secure_cookie=None):
    secure = os.getenv('COOKIE_SECURE','true').lower() == 'true' if secure_cookie is None else secure_cookie

    @asynccontextmanager
    async def lifespan(app):
        store = await run_in_threadpool(Store, database or configured_database())
        app.state.store = store
        app.state.finishing = asyncio.Lock()
        app.state.uploading = 0
        app.state.public_dashboard = None
        app.state.requests = {}
        stop = asyncio.Event()

        async def cleanup_loop():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=60)
                except TimeoutError:
                    try:
                        await run_in_threadpool(cleanup_recordings, store)
                    except Exception:
                        logging.exception('Could not scan incomplete recordings')

        cleaner = asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            stop.set()
            await cleaner
            await run_in_threadpool(store.close)

    app = FastAPI(title='Brickshift', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({'error':str(exc)},status_code=exc.status)

    @app.middleware('http')
    async def headers(request, call_next):
        limited = ((request.method == 'POST' and (request.url.path == '/api/run' or request.url.path.startswith('/api/finish/')))
                   or (request.method == 'GET' and request.url.path == '/api/dashboard'))
        if limited:
            now = time.monotonic()
            limits = request.app.state.requests
            # shortcut: per-process limits, use a shared edge limit before scaling workers.
            limits_copy = {key: value for key, value in limits.items() if value[0] > now - 60}
            limits.clear()
            limits.update(limits_copy)
            group = 'dashboard' if request.method == 'GET' else 'run' if request.url.path == '/api/run' else 'finish'
            key = (request.client.host, group)
            started, count = limits.get(key, (now, 0))
            if count >= {'dashboard': 120, 'run': 20, 'finish': 10}[group] or (key not in limits and len(limits) >= 10000):
                return JSONResponse({'error':'Too many requests. Retry shortly.'}, status_code=429,
                                    headers={'Retry-After':'60'})
            limits[key] = (started, count + 1)
        if request.method == 'POST':
            origin = request.headers.get('origin')
            if origin and urlsplit(origin).netloc != request.headers.get('host'):
                return JSONResponse({'error':'Open the game on its own website.'},status_code=403)
            upload = request.url.path.startswith('/api/finish/')
            required = 'application/octet-stream' if upload else 'application/json'
            if request.headers.get('content-type','').split(';')[0] != required:
                return JSONResponse({'error':'Unexpected recording format.'},status_code=415)
            try:
                size = int(request.headers.get('content-length','-1'))
            except ValueError:
                size = -1
            if not 0 < size <= (MAX_UPLOAD if upload else 4096):
                return JSONResponse({'error':'Invalid request size.'},status_code=413)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        if request.url.path.startswith('/api/') and request.url.path not in ('/api/model','/api/tutorial','/api/physics'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def operator(request, required=True):
        token = request.cookies.get('bsid','')
        user = request.app.state.store.operator(token) if token else None
        if required and not user:
            raise Problem(401,'Start a run in this browser to continue.')
        return user

    @app.get('/healthz')
    def health(request: Request):
        with request.app.state.store.db() as db:
            db.execute('SELECT id FROM episodes LIMIT 1')
        check_storage()
        return {'status':'ready'}

    @app.get('/api/model')
    def model():
        return FileResponse(ASSETS/'model.json.gz',media_type='application/json',
                        headers={'Content-Encoding':'gzip','Cache-Control':'public, max-age=600'})

    @app.get('/api/tutorial')
    def tutorial():
        return FileResponse(ASSETS/'tutorial.json.gz',media_type='application/json',
                            headers={'Content-Encoding':'gzip'})

    @app.get('/api/dashboard')
    def dashboard(request: Request):
        user = operator(request,False)
        if not user:
            cached = request.app.state.public_dashboard
            if cached and cached[0] > time.monotonic():
                return cached[1]
            result = dict(user=None, **request.app.state.store.standings())
            request.app.state.public_dashboard = (time.monotonic() + 10, result)
            return result
        return dict(user=user,**request.app.state.store.standings(user['id'] if user else None))

    @app.get('/api/physics')
    def physics():
        return FileResponse(ASSETS/'browser.xml', media_type='application/xml',
                            headers={'Cache-Control':'public, max-age=600'})

    @app.get('/vendor/mujoco.wasm')
    def wasm():
        return FileResponse(ROOT/'web/vendor/mujoco.wasm.gz', media_type='application/wasm',
                            headers={'Content-Encoding':'gzip', 'Cache-Control':'public, max-age=86400'})

    @app.post('/api/run')
    def run(request: Request, payload: dict, response: Response):
        token = request.cookies.get('bsid', '')
        nonce = payload.get('nonce')
        ticket(token, nonce)
        user = operator(request, False)
        store = request.app.state.store
        if user is None:
            user, token = store.create_guest()
            response.set_cookie('bsid',token,max_age=GUEST_SESSION_SECONDS,
                                secure=secure,httponly=True,samesite='strict')
        episode, offset = ticket(token, nonce)
        return {'run':episode, 'offset':offset, 'saved':store.has_episode(user['id'], episode)}

    @app.post('/api/finish/{nonce}')
    async def finish(request: Request, nonce: str):
        user = await run_in_threadpool(operator, request)
        store = request.app.state.store
        episode, offset = ticket(request.cookies['bsid'], nonce)
        receipt = {'run':episode, 'saved':True}
        if await run_in_threadpool(store.has_episode, user['id'], episode):
            return receipt
        lock = request.app.state.finishing
        if lock.locked():
            return JSONResponse({'error':'Another recording is saving. Retry shortly.'}, status_code=503,
                                headers={'Retry-After':'2'})
        if request.app.state.uploading >= 2:
            return JSONResponse({'error':'Too many uploads. Retry shortly.'}, status_code=503,
                                headers={'Retry-After':'2'})
        request.app.state.uploading += 1
        try:
            with TemporaryFile() as source:
                try:
                    size = 0
                    started = time.monotonic()
                    async with asyncio.timeout(120):
                        stream = request.stream().__aiter__()
                        while True:
                            try:
                                async with asyncio.timeout(10):
                                    chunk = await anext(stream)
                            except StopAsyncIteration:
                                break
                            size += len(chunk)
                            if size > MAX_UPLOAD:
                                raise Problem(413, 'Recording is too large.')
                            elapsed = time.monotonic() - started
                            if elapsed > 10 and size < elapsed * 65536:
                                raise Problem(408, 'Upload is too slow. Retry saving.')
                            await run_in_threadpool(source.write, chunk)
                except TimeoutError:
                    raise Problem(408, 'Upload timed out. Retry saving.') from None
                if lock.locked():
                    return JSONResponse({'error':'Another recording is saving. Retry shortly.'}, status_code=503,
                                        headers={'Retry-After':'2'})
                async with lock:
                    def save():
                        with store.episode_guard(episode):
                            if not store.has_episode(user['id'], episode):
                                source.seek(0)
                                verify_and_save(store, user, episode, offset, source)
                    await run_in_threadpool(save)
        finally:
            request.app.state.uploading -= 1
        return receipt

    @app.get('/api/episode/{episode}')
    def episode(request: Request, episode: str):
        data = request.app.state.store.download(operator(request)['id'],episode)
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
        store = request.app.state.store
        return file_download(lambda out: store.copy_artifact(user, episode, kind, out),
                             f'brickshift-{episode}.{kind}', FORMATS[kind])

    @app.get('/api/dataset')
    def dataset(request: Request):
        user = operator(request)['id']
        store = request.app.state.store
        return file_download(lambda out: store.export(out, user), 'brickshift-demos.zip', 'application/zip')

    app.mount('/',StaticFiles(directory=ROOT/'web',html=True),name='playroom')
    return app


app = create_app()

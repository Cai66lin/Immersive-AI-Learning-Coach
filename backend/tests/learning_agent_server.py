"""仅新8492 HTTP适配，不加载完整后端、生产配置或生成队列。"""

from contextlib import asynccontextmanager
import importlib.util
from pathlib import Path
import sys


PROJECT = Path(__file__).resolve().parents[2]

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


spec = importlib.util.spec_from_file_location('bilinote_agent_router', PROJECT / 'backend' / 'app' / 'routers' / 'learning_agent.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def create_adapter(instance='live', transport=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.bridge = module.Bridge(instance, transport)
        yield
        await app.state.bridge.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(module.router)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({'error': 'invalid_input'}, status_code=422)

    @app.middleware('http')
    async def local_only(request: Request, call_next):
        if request.client and request.client.host not in ('127.0.0.1', '::1', 'testclient'):
            return JSONResponse({'error': 'local_only'}, status_code=403)
        origin = request.headers.get('origin')
        if origin and origin != 'http://127.0.0.1:3019':
            return JSONResponse({'error': 'origin_denied'}, status_code=403)
        if not request.url.path.startswith('/api/learning-agent/'):
            return JSONResponse({'error': 'route_denied'}, status_code=404)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response
    return app



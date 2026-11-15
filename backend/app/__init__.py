from bilinote_runtime.profile import bootstrap

bootstrap()

from fastapi import FastAPI

from .routers import note, provider, model, config, chat
from bilinote_runtime.profile import is_desktop



def create_app(lifespan) -> FastAPI:
    app = FastAPI(title="BiliNote",lifespan=lifespan)
    from .routers import note_repository, note_transfer
    app.include_router(note_repository.router, prefix='/api')
    app.include_router(note_transfer.router, prefix='/api')
    app.include_router(note.router, prefix="/api")
    app.include_router(provider.router, prefix="/api")
    app.include_router(model.router,prefix="/api")
    app.include_router(config.router,  prefix="/api")
    app.include_router(chat.router, prefix="/api")
    if is_desktop():
        from bilinote_runtime.desktop_diagnostics import emit, failure
        @app.middleware('http')
        async def desktop_diagnostics(request, call_next):
            try:
                response = await call_next(request)
            except Exception as error:
                emit('request_failed', failure(error))
                raise
            if response.status_code >= 400:
                emit('request_failed', 'request_rejected')
            return response
        from .routers import model_settings, learning_agent, project_data, task_trash
        app.include_router(model_settings.router, prefix='/api')
        app.include_router(learning_agent.router)
        app.include_router(project_data.router, prefix='/api')
        app.include_router(task_trash.router, prefix='/api')

    return app

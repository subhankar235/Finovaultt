import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.core.config import get_settings
from app.core.database import (
    DatabaseSchemaError,
    check_database,
    classify_database_error,
    close_database,
)
from app.core.middleware import AuditMiddleware, CSRFMiddleware, add_request_id
from app.core.exceptions import register_exception_handlers
from app.core.redis_config import redis_health_check, close_redis
from app.api.v1.router import api_router

logger = logging.getLogger(__name__)

async def on_startup():
    if not get_settings().gemini_api_key.strip():
        logger.warning(
            'GEMINI_API_KEY is not configured; RAG document embedding and '
            'semantic search will be unavailable until it is set.'
        )
    try:
        import asyncio
        from app.integrations.storage_client import ensure_bucket
        await asyncio.to_thread(ensure_bucket)
    except Exception:
        logger.exception('Document storage initialization failed.')
        raise
    from app.services.workflow_recovery_service import start_workflow_recovery_task
    start_workflow_recovery_task()


async def on_shutdown():
    from app.services.workflow_recovery_service import stop_workflow_recovery_task
    await stop_workflow_recovery_task()


async def health(): return {'status':'ok'}


async def database_health(request: Request):
    try:
        await check_database()
    except Exception as exc:
        category = classify_database_error(exc)
        request_id = getattr(request.state, 'request_id', None)
        logger.warning('database_health_failed', extra={
            'request_id': request_id, 'failure_category': category,
        })
        content = {
            'status': 'not_ready',
            'database': {'status': 'unavailable', 'category': category},
            'request_id': request_id,
        }
        if isinstance(exc, DatabaseSchemaError):
            content['database']['missing_tables'] = list(exc.missing_tables)
        return JSONResponse(status_code=503, content=content)
    return {'status': 'ready', 'database': {'status': 'ok'}}


async def redis_health(request: Request):
    result = await redis_health_check()
    status_code = 200 if result.get('ping') else 503
    return JSONResponse(status_code=status_code, content=result)


def create_app()->FastAPI:
    app=FastAPI(title='NidhiTrack',version='1.0.0')
    settings=get_settings()
    origins={x.strip() for x in settings.cors_origins.split(',') if x.strip()}
    if settings.frontend_origin.strip():
        origins.add(settings.frontend_origin.strip())
    app.add_middleware(AuditMiddleware); app.add_middleware(CSRFMiddleware); app.middleware('http')(add_request_id)
    app.add_middleware(CORSMiddleware,allow_origins=sorted(origins),allow_credentials=True,allow_methods=['GET','POST','PUT','PATCH','DELETE','OPTIONS'],allow_headers=['*'],expose_headers=['X-Request-ID','Authorization'],max_age=86400)
    register_exception_handlers(app); app.include_router(api_router,prefix='/api/v1')
    app.add_api_route('/',health,methods=['GET']); app.add_api_route('/health',health,methods=['GET'])
    app.add_api_route('/health/ready',database_health,methods=['GET'])
    app.add_api_route('/health/database',database_health,methods=['GET'])
    app.add_api_route('/health/redis',redis_health,methods=['GET'])
    app.add_event_handler('startup',on_startup); app.add_event_handler('shutdown',on_shutdown)
    app.add_event_handler('shutdown',close_database)
    app.add_event_handler('shutdown',close_redis)
    return app
app=create_app()

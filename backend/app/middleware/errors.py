import logging
from fastapi import Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability.request_id import HEADER_NAME, request_id_var

logger = logging.getLogger("vaultai")


async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    logger.warning(f"{exc.status_code} - {exc.detail}")
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=getattr(exc, "headers", None),   # keeps Retry-After (429) and WWW-Authenticate (401)
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        # jsonable_encoder: when our own validator raises ValueError, errors() carries the exception object
        # in ctx, which JSONResponse cannot serialise (the request would crash instead of returning 422).
        content={
            "detail": jsonable_encoder(exc.errors())
        }
    )


async def generic_exception_handler(request: Request, exc: Exception):
    # This handler runs *outside* RequestIdMiddleware, which has already finished and cleared
    # the request-id context. Restore it from request.state so the traceback line and the
    # response both carry the id.
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        request_id_var.set(request_id)
    logger.error("Unhandled error", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": request_id},
        headers={HEADER_NAME: request_id} if request_id else None,
    )

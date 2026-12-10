from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends
import asyncio
import os
import uvicorn
import logging

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes import auth
from app.middleware.auth import get_current_user
from app.models.user import User
from app.routes import expenses
from app.middleware.errors import (
    http_exception_handler,
    validation_exception_handler,
    generic_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.vectordb.qdrant_client import init_collection
from app.routes import rag
from app.middleware.logging import log_requests
from app.routes import insights
from app.routes import executions
from app.routes.system import router as system_router
from app.routes import plans
from app.routes import bills
from app.routes import voice
from app.routes import feedback
from app.routes import tokens
from app.mcp.server import build_server as build_mcp_server
from app.middleware.mcp_auth import McpAuthMiddleware
from app.core.redis import close_redis
from app.observability.metrics import (
    install_llm_metrics,
    metrics_middleware,
    router as metrics_router,
)
from app.llm.gateway import add_span_hook
from app.observability.tracing import TracingMiddleware, shutdown_tracing, start_llm_generation
from app.observability.request_id import (
    HEADER_NAME as REQUEST_ID_HEADER,
    LOG_FORMAT,
    RequestIdMiddleware,
    install_request_id_logging,
)

# ── MCP gateway (V9) ──────────────────────────────────────────────────────────
# Streamable HTTP at /mcp/ (note the trailing slash), every request checked by McpAuthMiddleware.
# Its session manager must run for the app's whole life, hence the lifespan below.
mcp_server = build_mcp_server()
mcp_http_app = mcp_server.streamable_http_app()


# ── Startup / shutdown ────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        init_collection()
        print("Qdrant connected")
    except Exception as e:
        print("Qdrant unavailable — RAG disabled:", e)

    async with mcp_server.session_manager.run():
        yield

    await close_redis()
    await asyncio.to_thread(shutdown_tracing)   # flushes buffered traces; blocking, so off the event loop


app = FastAPI(title="VaultAI", lifespan=lifespan)  # redirect_slashes=True (default) — handles /expenses → /expenses/ automatically

# ── Middleware (order matters: added last = runs first) ───────────────────────

# 1. ProxyHeadersMiddleware — must be outermost so it rewrites X-Forwarded-*
#    headers before CORS sees the request. Tells uvicorn the real scheme is
#    https even though HF Spaces terminates SSL at the nginx proxy.
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

# 2. CORS — separate call, correct syntax
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "https://*.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER],   # lets browser JS read X-Request-ID from API responses
)

# ── Exception handlers ────────────────────────────────────────────────────────
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, generic_exception_handler)

# ── HTTP middleware ───────────────────────────────────────────────────────────
app.middleware("http")(log_requests)
app.middleware("http")(metrics_middleware)   # added after log_requests -> runs first (outermost)

# 3. Langfuse request trace — only for /plans, /insights, /executions, /rag, and only when
#    Langfuse keys are configured. Must sit BELOW RequestIdMiddleware (added before it) so the
#    trace can record the request id.
app.add_middleware(TracingMiddleware)

# 4. Request IDs — added last, so it is the outermost layer: even CORS preflights and
#    rejected requests get an id, and every log line below it can print it.
app.add_middleware(RequestIdMiddleware)

# ── LLM metrics: the gateway calls this after every Groq request ──────────────
install_llm_metrics()

# ── LLM tracing: Langfuse generation per Groq call (does nothing without keys) ────
add_span_hook(start_llm_generation)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(auth.router)
app.include_router(expenses.router)
app.include_router(insights.router)
app.include_router(executions.router)
app.include_router(system_router)
app.include_router(plans.router)
app.include_router(rag.router)
app.include_router(bills.router)
app.include_router(voice.router)
app.include_router(feedback.router)
app.include_router(tokens.router)    # V9: personal access tokens for MCP clients
app.include_router(metrics_router)   # GET /metrics (off unless METRICS_TOKEN is set)
app.mount("/mcp", McpAuthMiddleware(mcp_http_app))

# ── Logging ───────────────────────────────────────────────────────────────────
install_request_id_logging()   # every log record gets .request_id (must run before the first log line)
logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,         # "time | LEVEL | request-id | message"
)


# ── Routes ────────────────────────────────────────────────────────────────────
@app.get("/")
def root():
    return {"status": "VaultAI API Running"}

@app.get("/health")
def health():
    return {"status": "ok", "env": settings.ENV}

@app.get("/me")
async def me(current_user: User = Depends(get_current_user)):
    return {"id": current_user.id, "email": current_user.email}

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)
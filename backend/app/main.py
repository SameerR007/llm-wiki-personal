"""FastAPI entry point: `cd backend && .venv/bin/uvicorn app.main:app --port 8000`."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import tracing
from .api.routes import router
from .state import AppContext, build_context

log = logging.getLogger("kg")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    tracing.shutdown()  # flush pending traces (no-op when tracing is off)


def create_app(ctx: AppContext | None = None) -> FastAPI:
    app = FastAPI(title="Personal knowledge graph", version="1.0", lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.ctx = ctx or build_context()
    problems = app.state.ctx.settings.problems()
    if problems:
        log.warning("Configuration problems (see /api/health): %s", " ".join(problems))
    app.include_router(router)
    # optional Langfuse tracing (off unless the LANGFUSE_* settings are set); flushed on shutdown
    if ctx is None or app.state.ctx.settings.tracing:
        tracing.configure(app.state.ctx.settings)
    return app


def __getattr__(name):  # lazily build the app so importing app.main in tests has no side effects
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)

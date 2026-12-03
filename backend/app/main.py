"""GovMatch API: Government Opportunity Finder backend.

All data access is GraphQL at /graphql (GraphiQL explorer in a browser).
The only REST route is the ops health check.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .gql import router as graphql_router
from .services import embeddings, llm, local_llm

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def _lifespan(_: FastAPI):
    """Start loading both models in the background, so the server answers /api/health
    at once and the first match does not pay for the load."""
    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, embeddings.warmup)
    loop.run_in_executor(None, local_llm.warmup)  # MLX model load (~30s, once)
    yield


app = FastAPI(title="GovMatch", version="0.2.0", lifespan=_lifespan)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(graphql_router)  # GraphQL at /graphql


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "relevance_judge": local_llm.provider_name(),
        "extraction": llm.provider(),
        "api": "graphql",
        "endpoint": "/graphql",
    }

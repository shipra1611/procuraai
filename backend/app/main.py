from contextlib import asynccontextmanager

import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import config, db
from app.api.routes import router
from app.api.routes_agent import router as agent_router
from app.api.routes_docs import router as docs_router
from app.api.routes_ops import router as ops_router
from app.api.routes_stats import router as stats_router
from app.domain.rules.engine import validate_po
from app.domain.rules.models import MasterData, PurchaseOrder, ValidationResult
from app.workflow.state_machine import InvalidTransition


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_engine(config.database_url())
    yield
    await db.dispose_engine()


app = FastAPI(title="ProcuraAI", version="0.2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(","),
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(router)
app.include_router(ops_router)
app.include_router(docs_router)
app.include_router(agent_router)
app.include_router(stats_router)


@app.exception_handler(InvalidTransition)
async def _invalid_transition(_: Request, exc: InvalidTransition):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


class ValidateRequest(BaseModel):
    po: PurchaseOrder
    master: MasterData


@app.post("/v1/po/validate", response_model=ValidationResult)
def validate_stateless(req: ValidateRequest) -> ValidationResult:
    """Stateless, unauthenticated pure-function validation (no DB, no tenant data)."""
    return validate_po(req.po, req.master)

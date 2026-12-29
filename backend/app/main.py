"""FastAPI entry point. Run from backend/:  uvicorn app.main:app --port 8010"""
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field

from .config import settings
from .data import DataError
from .service import Conflict, NotFound, Service

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(app.state, "service"):      # tests put their own service here first
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        app.state.service = Service()
    if app.state.service.state is None:
        try:
            app.state.service.refresh()
        except DataError as exc:
            app.state.data_problems = exc.problems
            log.error("Dataset not loaded: %s", exc)
    yield
    app.state.service.close()


app = FastAPI(
    title="UPI Fraud Network Detection API",
    version="1.0.0",
    lifespan=lifespan,
    description="Flags suspicious UPI account networks for investigation. "
                "Risk scores are investigation priorities, not proof of fraud. Synthetic data only.\n\n"
                "Endpoints that change data, export a case, read the audit log or call the AI model need the "
                "`X-API-Key` header.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Content-Type", "X-API-Key", "X-Analyst"],
)


@app.exception_handler(NotFound)
def _not_found(_: Request, exc: NotFound):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(Conflict)
def _conflict(_: Request, exc: Conflict):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(DataError)
def _bad_data(_: Request, exc: DataError):
    return JSONResponse({"detail": "The dataset is not valid", "problems": exc.problems}, status_code=422)


def raw_service(request: Request) -> Service:
    return request.app.state.service


def service(request: Request) -> Service:
    svc = request.app.state.service
    if svc.state is None:
        problems = getattr(request.app.state, "data_problems", [])
        raise HTTPException(503, f"No dataset loaded: {'; '.join(problems)}. Generate one with POST /dataset/generate.")
    return svc


def actor(key: Annotated[str | None, Depends(APIKeyHeader(name="X-API-Key", auto_error=False))],
          x_analyst: Annotated[str, Header(max_length=60, description="Name for the audit log (not verified)")]
          = "analyst") -> str:
    """Checks the API key and returns the name to record."""
    if not settings.api_key:
        raise HTTPException(503, "API_KEY is not set on the server")
    if not key or not hmac.compare_digest(key.encode(), settings.api_key.encode()):
        raise HTTPException(401, "Missing or wrong X-API-Key")
    return x_analyst.strip() or "analyst"


Svc = Annotated[Service, Depends(service)]
Actor = Annotated[str, Depends(actor)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=200)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ComplaintIn(Body):
    txn_id: str = Field(min_length=1, max_length=40, examples=["TXN0000123"])
    category: Literal["investment_scam", "impersonation", "task_scam", "phishing", "unknown_debit",
                      "wrong_transfer", "goods_not_received", "payment_dispute", "other"]
    description: str = Field("", max_length=500)


class CaseIn(Body):
    status: Literal["under_review", "confirmed_suspicious", "cleared"]
    reason: str = Field(min_length=5, max_length=500)


class GenerateIn(Body):
    accounts: int = Field(3000, ge=500, le=5000)
    days: int = Field(30, ge=10, le=60)
    seed: int = Field(42, ge=0, le=2**31)


# ---------- system ----------
def _llm_status() -> str:
    if settings.llm_provider == "ollama":
        try:
            tags = httpx.get(f"{settings.ollama_url}/api/tags", timeout=2).json()
            names = {m["name"] for m in tags.get("models", [])}
            return "up" if settings.ollama_model in names else f"model {settings.ollama_model} not pulled"
        except Exception as exc:
            return f"down ({type(exc).__name__})"
    if settings.llm_provider == "claude":
        return "configured"
    return "disabled (rule-based explanations only)"


@app.get("/health", tags=["system"])
def health(svc: Annotated[Service, Depends(raw_service)]):
    st = svc.state
    return {
        "status": "ok",
        "neo4j": "up" if st and st.graph.neo else "not in use (in-memory graph)",
        "llm_provider": settings.llm_provider, "llm": _llm_status(), "dataset_present": st is not None,
    }


@app.get("/auth/check", tags=["system"])
def auth_check(who: Actor):
    """Lets the dashboard test a key."""
    return {"ok": True, "analyst": who}


@app.post("/admin/refresh", tags=["system"])
def refresh(svc: Annotated[Service, Depends(raw_service)], who: Actor):
    """Reload the data files and config/risk.yaml, then run detection again."""
    svc.refresh()
    svc.store.audit(svc.state.ds.dataset_id, who, "refreshed", "dataset")
    return svc.stats()


@app.post("/dataset/generate", tags=["system"])
def generate(svc: Annotated[Service, Depends(raw_service)], who: Actor, body: GenerateIn):
    """Replace the synthetic dataset. Cases and complaints for the old one are kept but no longer shown."""
    return svc.regenerate(who, body.accounts, body.days, body.seed)


# ---------- investigation ----------
@app.get("/stats", tags=["investigate"])
def stats(svc: Svc):
    return svc.stats()


@app.get("/alerts", tags=["investigate"])
def alerts(svc: Svc, band: Literal["high", "medium", "low"] | None = None,
           status: Literal["new", "under_review", "confirmed_suspicious", "cleared"] | None = None,
           factor: Annotated[str | None, Query(max_length=40)] = None,
           q: Annotated[str | None, Query(max_length=60)] = None, offset: Offset = 0, limit: Limit = 50):
    """Highest risk first. Without `band`, returns high and medium."""
    return svc.alerts(band, status, factor, q, offset, limit)


@app.get("/accounts", tags=["investigate"])
def search(svc: Svc, q: Annotated[str, Query(min_length=2, max_length=60)], limit: Limit = 20):
    """Search every account, merchants included, by account id or VPA."""
    return svc.search(q, limit)


@app.get("/accounts/{account_id}", tags=["investigate"])
def account(svc: Svc, account_id: str):
    return svc.account(account_id)


@app.get("/accounts/{account_id}/transactions", tags=["investigate"])
def transactions(svc: Svc, account_id: str, direction: Literal["in", "out"] | None = None,
                 evidence_only: bool = False, offset: Offset = 0, limit: Limit = 50):
    return svc.transactions(account_id, direction, evidence_only, offset, limit)


@app.get("/accounts/{account_id}/graph", tags=["investigate"])
def graph(svc: Svc, account_id: str, depth: Annotated[int, Query(ge=1, le=3)] = 1,
          limit: Annotated[int, Query(ge=5, le=200)] = 60):
    return svc.graph(account_id, depth, limit)


@app.get("/accounts/{account_id}/trail", tags=["investigate"])
def trail(svc: Svc, account_id: str, direction: Literal["forward", "backward", "both"] = "forward",
          max_hops: Annotated[int, Query(ge=1, le=10)] = 6, window_hours: Annotated[int, Query(ge=1, le=72)] = 24):
    """Follow the money in time order: where it went (forward), where it came from (backward), or both.
    Trails continue through accounts abroad. Hops before the account are negative."""
    return svc.trail(account_id, direction, max_hops, window_hours)


@app.get("/international", tags=["investigate"])
def international(svc: Svc):
    """Incoming, outgoing and foreign-to-foreign totals, each by country."""
    return svc.international()


@app.get("/international/transactions", tags=["investigate"])
def international_transactions(svc: Svc, flow: Literal["incoming", "outgoing", "abroad"], flagged: bool = False,
                               offset: Offset = 0, limit: Limit = 50):
    """Newest first. `flagged` keeps only payments with a high-risk account on either side."""
    return svc.international_transactions(flow, flagged, offset, limit)


@app.post("/accounts/{account_id}/explain", tags=["investigate"])
def explain(svc: Svc, _: Actor, account_id: str):
    """AI explanation, checked against the evidence. Falls back to a rule-based one."""
    return svc.explain(account_id)


# ---------- casework ----------
@app.get("/complaints", tags=["casework"])
def complaints(svc: Svc, offset: Offset = 0, limit: Limit = 50):
    rows = sorted(svc.state.complaints, key=lambda c: (c["source"] == "dashboard", c["filed_at"]), reverse=True)
    return {"total": len(rows), "items": rows[offset:offset + limit]}


@app.post("/complaints", tags=["casework"], status_code=201)
def add_complaint(svc: Svc, who: Actor, body: ComplaintIn):
    """Report the receiver of a transaction. Scores update straight away."""
    return svc.add_complaint(who, body.txn_id, body.category, body.description)


@app.get("/cases", tags=["casework"])
def cases(svc: Svc):
    return svc.cases()


@app.patch("/cases/{account_id}", tags=["casework"])
def update_case(svc: Svc, who: Actor, account_id: str, body: CaseIn):
    return svc.update_case(who, account_id, body.status, body.reason)


@app.get("/cases/{account_id}/export", tags=["casework"])
def export_case(svc: Svc, who: Actor, account_id: str, response: Response):
    """STR-style draft with full VPAs. Each export is written to the audit log."""
    report = svc.export_case(who, account_id)
    response.headers["Content-Disposition"] = f'attachment; filename="case-{account_id}.json"'
    return report


@app.get("/audit", tags=["casework"])
def audit(svc: Annotated[Service, Depends(raw_service)], _: Actor,
          target: Annotated[str | None, Query(max_length=40)] = None, limit: Limit = 100):
    return svc.store.audit_log(target, limit)

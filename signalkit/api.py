"""
signalkit/api.py
================
The Signal HTTP API.

Endpoints:
  GET  /                       — interactive dashboard (single self-contained page)
  GET  /api                    — service index (JSON)
  GET  /health                 — liveness + version
  POST /ask                    — ask the analyst; response carries the decision_id
  POST /compare                — one offence scope across SA regions
  GET  /decisions              — read back the audit trail (the governance log, live)
  GET  /decisions/{decision_id} — resolve one decision_id to its published audit entry
  POST /decisions/{decision_id}/review — record a human review/override (needs the API key)
  GET  /governance/summary     — aggregate governance posture (review rate, risk tiers)
  GET  /governance/register    — DTA-style register of in-scope AI use cases
  GET  /governance/transparency — DTA-style AI transparency statement, generated from the log
  GET  /governance/model-card  — analyst model card with live narrative-faithfulness results
  GET  /governance/impact-assessment — DTA-style AI use-case impact assessment, from the log
  GET  /datasets, /datasets/{name}, /resources/… — open-data explorer, off unless
                                 SIGNAL_EXPLORER=1

Run locally:
    uvicorn signalkit.api:app --reload

The /decisions endpoint is deliberately public in this product: the point of
Signal is that every AI-assisted answer is traceable, so the audit trail is
part of the user-facing surface, not a hidden ops file.

What is published is a copy without anything a visitor or reviewer typed freely (see
signalkit/analyst/public_view.py). A visitor's question is dropped here, at the
edge: it isn't logged, and the model never sees it.
"""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import io
import ipaddress
import os
import re
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

import signalkit
from signalkit.analyst.core import (
    MAX_QUESTION,
    AnalyseRequest,
    Analyst,
    AnalystQuery,
    CompareQuery,
    MultiQuery,
    NoDataError,
    ReviewRequest,
)
from signalkit.analyst.public_view import public_view
from signalkit.data import catalogue
from signalkit.data.sa_crime import DataUnavailable, snapshot_meta
from signalkit.ratelimit import RateLimiter

DASHBOARD_PATH = Path(__file__).parent / "static" / "index.html"

# Free text in an address, such as a dataset's title.
Text = Annotated[str, Query(max_length=MAX_QUESTION)]

# How many questions one visitor can ask in an hour.
DEFAULT_VISITOR_LIMIT = 60

# A visitor's first few in an hour are always answered. The rest come out of a number
# all visitors share, which slows how fast anyone can fill the audit log. Without the
# first few, a handful of people could use up that number and shut everyone else out.
FIRST_QUESTIONS = 10
DEFAULT_SHARED_LIMIT = 300

# The longest request accepted, in bytes, and how many seconds it may take to arrive.
# The longest real one is well under half this.
MAX_REQUEST = 20_000
MAX_WAIT = 10

# The two libraries the page loads, each pinned to one version's folder.
LEAFLET = "https://unpkg.com/leaflet@1.9.4/"
PLOTLY = "https://cdn.jsdelivr.net/npm/plotly.js-basic-dist-min@3.6.0/"


def _client_key(request: Request) -> str:
    """Identify the caller for the per-visitor limit.

    Modal puts the visitor's address here. The X-Forwarded-For header is never read,
    because a visitor can write anything in it. One home often holds a whole /56 block
    of IPv6 addresses, so the block counts as one visitor."""
    host = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if address.version == 4:
        return host
    if address.ipv4_mapped:  # an IPv4 visitor, written the IPv6 way
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network(f"{host}/56", strict=False))


def _require_api_key(request: Request) -> None:
    """Reviews are an official act, so they are closed until SIGNAL_API_KEY is set,
    and then need a matching X-API-Key header."""
    required = os.environ.get("SIGNAL_API_KEY")
    if not required:
        raise HTTPException(status_code=403, detail="Reviews are closed on this deployment.")
    given = request.headers.get("x-api-key", "")
    if not hmac.compare_digest(given.encode(), required.encode()):
        raise HTTPException(status_code=401, detail="A valid X-API-Key is required.")


def _explorer_on() -> bool:
    return os.environ.get("SIGNAL_EXPLORER") == "1"


def _require_explorer() -> None:
    if not _explorer_on():
        raise HTTPException(status_code=404, detail="The open-data explorer is switched off.")


def _content_security_policy(page: str) -> str:
    """Tell the browser which scripts may run on the dashboard: Signal's own, known by
    its fingerprint, and the two chart libraries. A script planted in any piece of
    data is refused even if the page forgot to escape it."""
    own = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
        for body in re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    )
    return "; ".join([
        "default-src 'none'",
        f"script-src {own} {LEAFLET} {PLOTLY}",
        f"style-src 'unsafe-inline' {LEAFLET}",
        f"img-src 'self' data: blob: https://*.tile.openstreetmap.org {LEAFLET}",
        "connect-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
    ])


class SmallRequests:
    """Refuse a request over MAX_REQUEST bytes, or one that takes over MAX_WAIT seconds
    to arrive. This counts what arrives, because a request can leave out how long it is."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        parts = []

        async def collect() -> int:
            size, more = 0, True
            while more and size <= MAX_REQUEST:
                parts.append(await receive())
                size += len(parts[-1].get("body", b""))
                more = parts[-1].get("more_body", False)
            return size

        refusal = None
        try:
            if await asyncio.wait_for(collect(), MAX_WAIT) > MAX_REQUEST:
                refusal = JSONResponse({"detail": "That request is too long."}, status_code=413)
        except asyncio.TimeoutError:
            refusal = JSONResponse({"detail": "That request took too long."}, status_code=408)
        if refusal:
            return await refusal(scope, receive, send)

        async def replay():
            return parts.pop(0) if parts else await receive()

        await self.app(scope, replay, send)


def create_app(
    analyst: Analyst | None = None,
    rate_limiter: RateLimiter | None = None,
    shared_limiter: RateLimiter | None = None,
    visitor_limiter: RateLimiter | None = None,
) -> FastAPI:
    app = FastAPI(
        title="Signal",
        version=signalkit.__version__,
        description=(
            "Interactive South Australian crime-data product with a governed analyst "
            "layer. Every answer is logged to an APS / EU-AI-Act aligned decision log "
            "and returns its decision_id."
        ),
    )
    app.state.analyst = analyst or Analyst()
    app.state.rate_limiter = rate_limiter or RateLimiter()
    app.state.shared_limiter = shared_limiter or RateLimiter(
        limit=int(os.environ.get("SIGNAL_SHARED_LIMIT", DEFAULT_SHARED_LIMIT)),
        window_seconds=60 * 60,
    )
    app.state.visitor_limiter = visitor_limiter or RateLimiter(
        limit=int(os.environ.get("SIGNAL_VISITOR_LIMIT", DEFAULT_VISITOR_LIMIT)),
        window_seconds=60 * 60,
    )
    app.state.first_limiter = RateLimiter(limit=FIRST_QUESTIONS, window_seconds=60 * 60)
    app.add_middleware(SmallRequests)
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.middleware("http")
    async def no_type_guessing(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def say_what_is_wrong(request: Request, error: RequestValidationError) -> JSONResponse:
        """Name the field and the rule. FastAPI's own reply also repeats what was sent."""
        detail = [{key: e[key] for key in ("type", "loc", "msg")} for e in error.errors()]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    def dashboard(response: Response) -> str:
        # The page only changes on deploy; let browsers keep it for 5 minutes.
        page = DASHBOARD_PATH.read_text(encoding="utf-8")
        response.headers["Cache-Control"] = "public, max-age=300"
        response.headers["Content-Security-Policy"] = _content_security_policy(page)
        return page

    @app.get("/api")
    def index() -> dict:
        try:
            meta = snapshot_meta()
            data = {"source": meta.get("source"), "window": meta.get("window"),
                    "fetched_at": meta.get("fetched_at")}
        except Exception:
            data = None
        return {
            "service": "signal",
            "version": signalkit.__version__,
            "docs": "/docs",
            "endpoints": ["/health", "/ask (POST)", "/decisions"],
            "data": data,
            "features": {
                "reviews": bool(os.environ.get("SIGNAL_API_KEY")),
                "explorer": _explorer_on(),
            },
        }

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": signalkit.__version__}

    def _seconds_to_wait(key: str, questions: int) -> float | None:
        """How long until these questions can be asked, or None if they can be asked now."""
        # The visitor's own limits come first, so what they refuse isn't taken from the rest.
        for limiter in (app.state.rate_limiter, app.state.visitor_limiter):
            wait = limiter.check(key, questions)
            if wait is not None:
                return wait
        if app.state.first_limiter.check(key, questions) is None:
            return None
        return app.state.shared_limiter.check("all", questions)

    def _enforce_rate_limit(request: Request, response: Response, questions: int = 1) -> None:
        limiter = app.state.rate_limiter
        key = _client_key(request)
        retry_after = _seconds_to_wait(key, questions)
        if retry_after is not None:
            wait = f"{retry_after} seconds"
            if retry_after >= 120:
                wait = f"about {round(retry_after / 60)} minutes"
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit reached. Try again in {wait}.",
                headers={"Retry-After": str(int(retry_after) + 1)},
            )
        response.headers["X-RateLimit-Limit"] = str(limiter.limit)
        response.headers["X-RateLimit-Remaining"] = str(limiter.remaining(key))

    @app.post("/ask")
    def ask(query: AnalystQuery, request: Request, response: Response) -> dict:
        _enforce_rate_limit(request, response)
        try:
            answer = app.state.analyst.ask(query.model_copy(update={"question": ""}))
        except NoDataError as e:
            raise HTTPException(
                status_code=404,
                detail={"message": str(e), "valid_values": e.suggestions},
            ) from e
        except DataUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        return answer.model_dump(mode="json")

    @app.post("/compare")
    def compare(query: CompareQuery, request: Request, response: Response) -> dict:
        _enforce_rate_limit(request, response)
        try:
            result = app.state.analyst.compare(query.model_copy(update={"question": ""}))
        except NoDataError as e:
            raise HTTPException(
                status_code=404,
                detail={"message": str(e), "valid_values": e.suggestions},
            ) from e
        except DataUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        return result.model_dump(mode="json")

    @app.post("/ask/multi")
    def ask_multi(query: MultiQuery, request: Request, response: Response) -> dict:
        """A compound question answered as a traceable tree of linked sub-decisions."""
        _enforce_rate_limit(request, response, questions=len(query.offenses))
        try:
            result = app.state.analyst.ask_multi(query.model_copy(update={"question": ""}))
        except NoDataError as e:
            raise HTTPException(
                status_code=404,
                detail={"message": str(e), "valid_values": e.suggestions},
            ) from e
        except DataUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        return result.model_dump(mode="json")

    @app.get("/decisions")
    def decisions(limit: int = Query(default=20, ge=1, le=100)) -> list[dict]:
        entries = app.state.analyst.recent_decisions(limit)
        return [public_view(e).model_dump(mode="json") for e in entries]

    @app.get("/decisions/verify")
    def verify_decisions() -> dict:
        """Re-walk the audit log's hash chain and report whether it is intact.

        Registered before /decisions/{decision_id} so 'verify' is not read as an id.
        """
        return app.state.analyst.verify_log().model_dump(mode="json")

    @app.get("/decisions/{decision_id}")
    def decision_by_id(decision_id: str) -> dict:
        entry = app.state.analyst.get_decision(decision_id)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail="No such decision in the audit log.",
            )
        return public_view(entry).model_dump(mode="json")

    @app.post("/decisions/{decision_id}/review")
    def record_review(decision_id: str, review: ReviewRequest, request: Request) -> dict:
        _require_api_key(request)  # privileged: recording official oversight
        entry = app.state.analyst.record_review(decision_id, review)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail="No such decision in the audit log.",
            )
        return public_view(entry).model_dump(mode="json")

    @app.get("/governance/summary")
    def governance_summary() -> dict:
        return app.state.analyst.governance_summary().model_dump(mode="json")

    @app.get("/governance/register")
    def governance_register() -> dict:
        """The DTA Policy v2.0 register of in-scope AI use cases, live."""
        return app.state.analyst.use_case_register().model_dump(mode="json")

    @app.get("/governance/transparency")
    def governance_transparency() -> dict:
        """A DTA-style AI transparency statement, generated from the log."""
        return app.state.analyst.transparency().model_dump(mode="json")

    @app.get("/governance/model-card")
    def governance_model_card() -> dict:
        """A model card for the analyst, with live faithfulness-eval results."""
        return app.state.analyst.model_card().model_dump(mode="json")

    @app.get("/governance/impact-assessment")
    def governance_impact_assessment() -> dict:
        """A DTA-style AI use-case impact assessment, generated from the log."""
        return app.state.analyst.impact_assessment().model_dump(mode="json")

    @app.get("/governance/faithfulness-eval")
    def governance_faithfulness_eval() -> dict:
        """How well the faithfulness check itself performs, against a labelled set."""
        return app.state.analyst.faithfulness_validation()

    @app.get("/governance/compliance-report")
    def governance_compliance_report() -> dict:
        """Map the live log to ISO/IEC 42001, NIST AI RMF and the DTA requirements."""
        return app.state.analyst.compliance_report().model_dump(mode="json")

    @app.get("/decisions.csv")
    def decisions_csv(limit: int = Query(default=1000, ge=1, le=10000)) -> Response:
        cols = [
            "decision_id", "timestamp", "model_name", "model_provider",
            "decision_category", "decision_made", "input_summary",
            "model_output_summary", "data_sources", "confidence_score",
            "human_review_required", "human_reviewer", "override_applied",
            "override_reason", "reviews_decision_id", "risk_category",
            "legislative_basis", "tags", "withheld",
        ]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for entry in app.state.analyst.recent_decisions(limit):
            row = public_view(entry).model_dump(mode="json")
            for field in ("data_sources", "tags", "withheld"):
                row[field] = "; ".join(row[field])
            writer.writerow(row)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=signal-decisions.csv"},
        )

    @app.get("/decisions.ndjson")
    def decisions_ndjson(limit: int = Query(default=1000, ge=1, le=10000)) -> Response:
        """The audit log as newline-delimited JSON — load straight into DuckDB,
        pandas, jq or a log pipeline."""
        lines = "\n".join(
            public_view(e).model_dump_json() for e in app.state.analyst.recent_decisions(limit)
        )
        return Response(
            content=lines + "\n" if lines else "",
            media_type="application/x-ndjson",
            headers={"Content-Disposition": "attachment; filename=signal-decisions.ndjson"},
        )

    # --- data.sa.gov.au catalogue explorer (off unless SIGNAL_EXPLORER=1) ---

    explorer = [Depends(_require_explorer)]

    def _check_portal(portal: str) -> None:
        if portal not in catalogue.PORTALS:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown portal '{portal}'. Choose: {', '.join(catalogue.PORTALS)}.",
            )

    @app.get("/datasets", dependencies=explorer)
    def datasets(
        q: Text = "",
        limit: int = Query(default=20, ge=1, le=50),
        portal: str = Query(default="sa"),
    ) -> list[dict]:
        _check_portal(portal)
        try:
            return [d.model_dump() for d in catalogue.search_datasets(q, limit, portal)]
        except Exception as e:  # the portal is a live external dependency
            raise HTTPException(status_code=502, detail=f"{portal} catalogue unavailable: {e}") from e

    @app.get("/datasets/{name}", dependencies=explorer)
    def dataset_detail(name: str, portal: str = Query(default="sa")) -> dict:
        _check_portal(portal)
        try:
            info = catalogue.dataset_info(name, portal)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"{portal} catalogue unavailable: {e}") from e
        if info is None:
            raise HTTPException(status_code=404, detail=f"No dataset '{name}' on {portal}.")
        return info.model_dump()

    @app.get("/resources/{resource_id}/preview", dependencies=explorer)
    def resource_preview(
        resource_id: str,
        title: Text = "",
        limit: int = Query(default=20, ge=1, le=100),
        portal: str = Query(default="sa"),
    ) -> dict:
        _check_portal(portal)
        try:
            return app.state.analyst.preview_dataset(resource_id, title, limit, portal)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Preview unavailable: {e}") from e

    @app.get("/resources/{resource_id}/analyse", dependencies=explorer)
    def resource_analyse(
        resource_id: str,
        title: Text = "",
        date_field: Text = "",
        value_field: Text = "",
        portal: str = Query(default="sa"),
    ) -> dict:
        _check_portal(portal)
        try:
            return app.state.analyst.analyse_resource(
                resource_id, title, date_field or None, value_field or None, portal=portal
            )
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Analysis unavailable: {e}") from e

    @app.post("/resources/analyse", dependencies=explorer)
    def resources_analyse(req: AnalyseRequest) -> dict:
        _check_portal(req.portal)
        try:
            return app.state.analyst.analyse_resources(req.resource_ids, req.title, req.portal)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Analysis unavailable: {e}") from e

    return app


app = create_app()

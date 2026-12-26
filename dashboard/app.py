"""FastAPI application for the SaaS License Dashboard."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Import config first so .env is loaded before collectors initialize.
from dashboard.config import REPO_ROOT
from dashboard.collectors import licenses, okta

STATIC_DIR = Path(__file__).resolve().parent / "static"
ARCHITECTURE_HTML = REPO_ROOT / "public-docs" / "visualizations" / "grc-jml-audit-architecture.html"

app = FastAPI(title="SaaS License Dashboard", version="1.0.0")


@app.middleware("http")
async def add_no_store_header(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/architecture")
def architecture():
    return FileResponse(ARCHITECTURE_HTML)


@app.get("/api/licenses")
def api_licenses():
    return licenses.collect_all_licenses()


@app.get("/api/pipeline/onboarding")
def api_pipeline_onboarding():
    return okta.collect_onboarding_pipeline()


@app.get("/api/pipeline/offboarding")
def api_pipeline_offboarding():
    return okta.collect_offboarding_pipeline()


@app.get("/api/health")
def api_health():
    result = licenses.collect_health()
    return JSONResponse(content=result, status_code=200 if result["ok"] else 503)

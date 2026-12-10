"""HTTP layer: GET /health and POST /decide."""
import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .compiler import llm_configured, llm_status
from .engine import ENGINE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)


def _json(status, body):
    return Response(content=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                    status_code=status, media_type="application/json")


def _reject_constant(value):
    raise ValueError(f"Not a JSON number: {value}")


@app.get("/health")
async def health():
    return JSONResponse({"status": "ok"})


@app.get("/")
async def root():
    return JSONResponse({"service": "Night Watch rule engine", "endpoints": ["GET /health", "POST /decide"],
                         "llm": llm_configured(), "llm_status": llm_status()})


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except Exception:
        return _json(400, {"error": "MALFORMED_JSON"})
    if not isinstance(ev, dict):
        return _json(400, {"error": "MALFORMED_JSON"})
    try:
        status, body = await ENGINE.handle(ev)
    except Exception:
        log.exception("unhandled error")
        return _json(400, {"error": "INVALID_FIELD"})
    return _json(status, body)

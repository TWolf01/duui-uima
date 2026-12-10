"""FastAPI service exposing duui-video-anonymize as a DUUI component."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
from typing import Any

import duui_logging
from duui_logging import log_error, log_info, log_warn
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field, ValidationError, field_validator

from clients import VideoPayload, load_service_urls, request_timeout_seconds, wait_for_downstream_services
from media import check_media_tools, max_media_bytes
from pipeline import run_pipeline


ROOT = Path(__file__).parent
VERSION = "2.0.0"


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        urls = load_service_urls()
        request_timeout_seconds()
        max_media_bytes()
        check_media_tools()
        await run_in_threadpool(wait_for_downstream_services, urls)
    except RuntimeError:
        log_error("Video anonymization service failed startup checks")
        raise
    log_info("Video anonymization service started")
    try:
        yield
    finally:
        log_info("Video anonymization service stopped")


app = FastAPI(
    lifespan=lifespan,
    docs_url="/api",
    redoc_url=None,
    title="DUUI Video Anonymization",
    description="Video anonymization for TTLab DUUI",
    version=VERSION,
    terms_of_service="https://www.texttechnologylab.org/legal_notice/",
    contact={
        "name": "Tim Wolf",
        "url": "https://www.texttechnologylab.org",
        "email": "T.Wolf@em.uni-frankfurt.de",
    },
    license_info={
        "name": "AGPL",
        "url": "http://www.gnu.org/licenses/agpl-3.0.en.html",
    },
)
duui_logging.add_logging(app, default_logger="duui-video-anonymize")
duui_logging.install(level=logging.INFO)
# Keep internal downstream URLs out of client-visible DUUI-Logs headers.
logging.getLogger("httpx").setLevel(logging.WARNING)


class ProcessRequest(BaseModel):
    """Incoming request serialized by communication.lua."""

    video: VideoPayload
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("options", mode="before")
    @classmethod
    def coerce_options(cls, value: Any) -> dict[str, Any]:
        # LuaJ encodes an empty Lua table as JSON `[]`.
        if value is None or isinstance(value, list):
            return {}
        if not isinstance(value, dict):
            raise ValueError("options must be a JSON object")
        return value


class ProcessResponse(BaseModel):
    """Response consumed by communication.lua."""

    video: VideoPayload


@app.get("/v1/typesystem")
def typesystem() -> Response:
    return Response((ROOT / "typesystem.xml").read_bytes(), media_type="application/xml")


@app.get("/v1/communication_layer", response_class=PlainTextResponse)
def communication_layer() -> str:
    return (ROOT / "communication.lua").read_text(encoding="utf-8")


@app.get("/v1/documentation")
def documentation() -> dict[str, str]:
    return {
        "annotator_name": "duui-video-anonymize",
        "version": VERSION,
        "implementation_lang": "Python",
    }


@app.get("/v1/details/input_output")
def input_output() -> dict[str, list[str]]:
    return {
        "inputs": ["org.texttechnologylab.annotation.type.Video"],
        "outputs": ["org.texttechnologylab.annotation.type.Video"],
    }


@app.get("/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/process", response_model=ProcessResponse)
async def process(raw_request: Request) -> ProcessResponse:
    try:
        data = await raw_request.json()
        # DUUI's Lua output stream can arrive as a JSON-encoded string.
        if isinstance(data, str):
            data = json.loads(data)
        request = ProcessRequest.model_validate(data)
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        log_warn("Invalid DUUI video anonymization request")
        raise HTTPException(status_code=422, detail="Invalid DUUI video anonymization request") from exc

    log_info("Starting video anonymization request")
    try:
        result = await run_in_threadpool(run_pipeline, request.video, request.options)
        log_info("Completed video anonymization request")
        return ProcessResponse(video=result)
    except ValueError as exc:
        log_warn(f"Rejected video anonymization request: {exc}")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        log_error(f"Video anonymization backend failed: {exc}")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        log_error("Unexpected failure in video anonymization request")
        raise HTTPException(status_code=500, detail="Internal video processing error") from exc

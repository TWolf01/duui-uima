"""REST API clients and configuration models for downstream DUUI services."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
import math
import os
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from duui_logging import log_info, log_warn
import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator


DEFAULT_TIMEOUT_SECONDS = 3600.0
MAX_ERROR_DETAIL_CHARS = 500
SUPPORTED_LANGUAGES = ("en", "de", "fr", "it", "es", "pt", "nl", "pl", "ru")


class VideoPayload(BaseModel):
    """UIMA Video annotation payload exchanged over DUUI JSON."""

    src: str
    mimetype: str | None = None
    length: float = -1
    fps: float = -1
    begin: int = 0
    end: int = 0


@dataclass(frozen=True)
class ServiceUrls:
    """Validated HTTP(S) base URLs for downstream anonymization services."""

    face_anon: str
    speaker_anon: str


def validate_service_url(env_name: str, raw_value: str) -> str:
    """Validate that a service URL is an explicit HTTP(S) URL without credentials."""
    value = raw_value.strip()
    try:
        parsed = urlsplit(value)
        port = parsed.port
        is_valid = (
            parsed.scheme in ("http", "https")
            and parsed.hostname is not None
            and parsed.username is None
            and parsed.password is None
            and (port is None or port > 0)
            and not parsed.query
            and not parsed.fragment
            and not any(ch.isspace() for ch in value)
        )
    except ValueError:
        is_valid = False

    if not is_valid:
        raise RuntimeError(f"{env_name} must be an explicit HTTP(S) service URL")
    return value.rstrip("/")


def load_service_urls() -> ServiceUrls:
    """Load and validate required downstream service URLs from environment variables."""
    return ServiceUrls(
        face_anon=validate_service_url("DUUI_FACE_ANON_URL", os.getenv("DUUI_FACE_ANON_URL", "")),
        speaker_anon=validate_service_url("DUUI_SPEAKER_ANON_URL", os.getenv("DUUI_SPEAKER_ANON_URL", "")),
    )


def request_timeout_seconds() -> float:
    raw = os.getenv("DUUI_REQUEST_TIMEOUT", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        timeout = float(raw)
    except ValueError as exc:
        raise RuntimeError("DUUI_REQUEST_TIMEOUT must be a positive number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise RuntimeError("DUUI_REQUEST_TIMEOUT must be a positive number")
    return timeout


def _check_service(client: httpx.Client, base_url: str, timeout: float) -> str | None:
    """Probe /v1/health, falling back to /v1/typesystem on 404 (e.g. duui-face_anon)."""
    for path in ("/v1/health", "/v1/typesystem"):
        try:
            resp = client.get(f"{base_url}{path}", timeout=timeout)
        except httpx.TimeoutException:
            return "request timed out"
        except httpx.HTTPError as exc:
            return redact_secret(str(exc)) or "connection failed"
        if 200 <= resp.status_code < 300:
            return None
        if resp.status_code != 404:
            return f"HTTP {resp.status_code}"
    return "HTTP 404"


def wait_for_downstream_services(
    urls: ServiceUrls,
    *,
    timeout_seconds: float = 30.0,
    http_client: httpx.Client | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Wait until both downstream services respond, retrying with backoff up to timeout_seconds."""
    deadline = clock() + timeout_seconds
    pending = [
        ("Face anonymization service", urls.face_anon),
        ("Speaker anonymization service", urls.speaker_anon),
    ]
    errors: dict[str, str] = {}
    delay = 1.0

    with (nullcontext(http_client) if http_client is not None else httpx.Client()) as client:
        while pending:
            next_pending = []
            for name, url in pending:
                err = _check_service(client, url, timeout=min(5.0, max(deadline - clock(), 1.0)))
                if err is None:
                    log_info(f"{name} is ready")
                else:
                    errors[name] = err
                    next_pending.append((name, url))
            pending = next_pending
            if not pending or (remaining := deadline - clock()) <= 0:
                break
            wait_time = min(delay, remaining)
            log_warn(f"Waiting for downstream services; retrying in {wait_time:.1f}s")
            sleep(wait_time)
            delay = min(delay * 2, 5.0)

    if pending:
        details = "; ".join(f"{name}: {errors[name]}" for name, _ in pending)
        raise RuntimeError(f"Downstream services not ready within {timeout_seconds:g}s ({details})")


def redact_secret(text: str, secret: str = "") -> str:
    """Remove sensitive tokens and bound error message length."""
    cleaned = text.replace(secret, "[REDACTED]") if secret else text
    if len(cleaned) > MAX_ERROR_DETAIL_CHARS:
        return cleaned[:MAX_ERROR_DETAIL_CHARS] + "..."
    return cleaned


def _clean_optional_value(value: Any) -> Any:
    if value is None or (isinstance(value, str) and value.strip() in ("", "None", "null")):
        return None
    return value


def _format_validation_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    location = ".".join(str(part) for part in err["loc"])
    msg = err["msg"].removeprefix("Value error, ")
    return f"Invalid option '{location}': {msg}" if location else msg


class FaceAnonOptions(BaseModel):
    """Configuration forwarded to duui-face_anon."""

    anon_type: Literal["redact", "single_align", "multiple_align"] = "redact"
    anon_degree: float = 1.25
    redact_type: Literal["blur", "black", "pixel"] = "black"
    face_type: str = "full_face"
    blur: int = Field(default=51, ge=1)
    pixel: int = Field(default=16, ge=1)
    diffusion_model: str = "sd2-community/stable-diffusion-2-1"
    clip_model: str = "openai/clip-vit-large-patch14"
    seed: int = 1
    guidance: float = 4.0
    inference_steps: int = Field(default=25, ge=1)
    vis_input: bool = False
    height: int | None = Field(default=None, ge=1)
    width: int | None = Field(default=None, ge=1)
    hf_token: str = ""
    sampling_mode: Literal["uniform", "adaptive"] = "uniform"
    frame_interval: int = Field(default=1, ge=1)
    segment_duration: float = Field(default=10.0, gt=0)
    representative_frames: int = Field(default=5, ge=1)
    model_ttl_seconds: int = Field(default=1800, ge=0)
    model_cache_size: int = Field(default=2, ge=1)

    @field_validator("height", "width", mode="before")
    @classmethod
    def coerce_optional_dimension(cls, value: Any) -> Any:
        return _clean_optional_value(value)

    @field_validator("hf_token", mode="before")
    @classmethod
    def coerce_hf_token(cls, value: Any) -> str:
        cleaned = _clean_optional_value(value)
        return "" if cleaned is None else str(cleaned)

    @model_validator(mode="after")
    def validate_generative_token(self) -> FaceAnonOptions:
        if self.anon_type != "redact" and not self.hf_token:
            raise ValueError("hf_token is required for generative face anonymization")
        return self

    @classmethod
    def from_raw_options(cls, raw_options: dict[str, Any]) -> FaceAnonOptions:
        data = {
            name: cleaned
            for name in cls.model_fields
            if name in raw_options and (cleaned := _clean_optional_value(raw_options[name])) is not None
        }
        data.setdefault("anon_type", os.getenv("DUUI_FACE_MODE", "").strip() or "redact")
        data.setdefault("redact_type", os.getenv("DUUI_REDACT_TYPE", "").strip() or "black")
        if data["anon_type"] != "redact":
            data.setdefault("hf_token", os.getenv("HF_TOKEN", "").strip())

        if str(data.get("anon_type", "")).strip() == "swap":
            raise ValueError("Video anonymization does not support anon_type='swap'")

        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ValueError(_format_validation_error(exc)) from exc


class SpeakerAnonOptions(BaseModel):
    """Configuration forwarded to duui-speaker-anonymization."""

    language: str = "en"

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        lang = value.strip().lower()
        if lang not in SUPPORTED_LANGUAGES:
            log_warn(f"Unsupported language '{redact_secret(value.strip())}'; falling back to 'en'")
            return "en"
        return lang

    @classmethod
    def from_raw_options(cls, raw_options: dict[str, Any]) -> SpeakerAnonOptions:
        language = _clean_optional_value(raw_options.get("language"))
        if language is None:
            language = os.getenv("DUUI_LANGUAGE", "").strip() or "en"
        return cls(language=str(language))


def _extract_error_detail(response: httpx.Response, secret: str = "") -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            if data.get("out_errors"):
                return redact_secret("; ".join(str(e) for e in data["out_errors"]), secret)
            if data.get("detail") is not None:
                return redact_secret(str(data["detail"]), secret)
    except ValueError:
        pass
    return redact_secret(response.text.strip() or "no error detail", secret)


def _post_json(
    http_client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    service_name: str,
    secret: str = "",
) -> dict[str, Any]:
    try:
        response = http_client.post(url, json=payload)
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"{service_name} request timed out") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"{service_name} request failed: {redact_secret(str(exc), secret)}") from exc

    if response.status_code >= 400:
        detail = _extract_error_detail(response, secret)
        raise RuntimeError(f"{service_name} returned HTTP {response.status_code}: {detail}")

    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{service_name} returned invalid JSON") from exc

    if not isinstance(body, dict):
        raise RuntimeError(f"{service_name} returned an unexpected response")
    return body


class FaceAnonClient:
    """REST client for duui-face_anon (/v1/process)."""

    def __init__(self, base_url: str, http_client: httpx.Client) -> None:
        self.base_url = base_url.rstrip("/")
        self.http_client = http_client

    @staticmethod
    def build_payload(video: VideoPayload, options: FaceAnonOptions) -> dict[str, Any]:
        payload = options.model_dump()
        # duui-face_anon expects literal "None" when no token is used; never send tokens in redact mode.
        payload["hf_token"] = "None" if options.anon_type == "redact" or not options.hf_token else options.hf_token
        payload["images"] = []
        payload["videos"] = [video.model_dump(exclude={"mimetype"})]
        return payload

    def anonymize_video(self, video: VideoPayload, options: FaceAnonOptions) -> VideoPayload:
        log_info("Calling duui-face_anon REST API")
        secret = "" if options.anon_type == "redact" else options.hf_token
        body = _post_json(
            self.http_client,
            f"{self.base_url}/v1/process",
            self.build_payload(video, options),
            "Face anonymization service",
            secret=secret,
        )

        out_errors = [redact_secret(str(err), secret) for err in (body.get("out_errors") or [])]
        output_videos = body.get("output_videos") or []

        if not isinstance(output_videos, list) or len(output_videos) != 1:
            detail = "; ".join(out_errors) if out_errors else "no output video returned"
            raise RuntimeError(f"Face anonymization failed: {detail}")

        result = output_videos[0]
        if not isinstance(result, dict) or not str(result.get("src") or "").strip():
            detail = "; ".join(out_errors) if out_errors else "returned video has empty src"
            raise RuntimeError(f"Face anonymization failed: {detail}")

        for warning in out_errors:
            log_warn(f"Face anonymization warning: {warning}")

        log_info("Completed duui-face_anon REST API call")
        return VideoPayload(
            src=result["src"],
            mimetype="video/mp4",
            length=float(result["length"]) if result.get("length") is not None else video.length,
            fps=float(result["fps"]) if result.get("fps") is not None else video.fps,
            begin=int(result["begin"]) if result.get("begin") is not None else video.begin,
            end=int(result["end"]) if result.get("end") is not None else video.end,
        )


class SpeakerAnonClient:
    """REST client for duui-speaker-anonymization (/v1/process)."""

    def __init__(self, base_url: str, http_client: httpx.Client) -> None:
        self.base_url = base_url.rstrip("/")
        self.http_client = http_client

    def anonymize_audio(self, audio_b64: str, options: SpeakerAnonOptions) -> str:
        log_info("Calling duui-speaker-anonymization REST API")
        body = _post_json(
            self.http_client,
            f"{self.base_url}/v1/process",
            {"audio": audio_b64, "options": {"language": options.language}},
            "Speaker anonymization service",
        )

        if warning := body.get("warning"):
            log_warn(f"Speaker anonymization warning: {redact_secret(str(warning))}")

        anonymized_audio = body.get("anonymized_audio")
        if not isinstance(anonymized_audio, str) or not anonymized_audio.strip():
            raise RuntimeError("Speaker anonymization service returned no audio")

        log_info("Completed duui-speaker-anonymization REST API call")
        return anonymized_audio

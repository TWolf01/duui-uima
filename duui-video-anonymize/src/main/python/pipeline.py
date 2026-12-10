"""Orchestrate video anonymization across duui-face_anon, local ffmpeg, and duui-speaker-anonymization."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import tempfile
from typing import Any

from duui_logging import log_info
import httpx

from clients import (
    FaceAnonClient,
    FaceAnonOptions,
    ServiceUrls,
    SpeakerAnonClient,
    SpeakerAnonOptions,
    VideoPayload,
    load_service_urls,
    request_timeout_seconds,
)
from media import (
    decode_base64,
    encode_base64,
    extract_audio_wav,
    is_silent_wav,
    mux_video_and_audio,
    probe_video,
    write_silent_wav,
)


SUPPORTED_VIDEO_MIMETYPES = ("video/mp4", "video/webm")


def _normalize_mimetype(mimetype: str | None) -> str | None:
    if not mimetype or not mimetype.strip():
        return None
    normalized = mimetype.split(";", 1)[0].strip().lower()
    if normalized not in SUPPORTED_VIDEO_MIMETYPES:
        raise ValueError("Input must be an MP4 or WebM video")
    return normalized


def run_pipeline(
    video: VideoPayload,
    raw_options: dict[str, Any] | None = None,
    *,
    service_urls: ServiceUrls | None = None,
    http_client: httpx.Client | None = None,
) -> VideoPayload:
    """Anonymize faces and voices in an MP4 or WebM video via REST API calls."""
    urls = service_urls or load_service_urls()
    timeout = request_timeout_seconds()
    options = raw_options or {}
    face_options = FaceAnonOptions.from_raw_options(options)
    speaker_options = SpeakerAnonOptions.from_raw_options(options)
    mimetype = _normalize_mimetype(video.mimetype)

    raw_input_bytes = decode_base64(video.src, "video")
    extension = ".webm" if mimetype == "video/webm" else ".mp4"

    with tempfile.TemporaryDirectory(prefix="duui-video-anonymize-") as temp_dir:
        workspace = Path(temp_dir)
        input_path = workspace / f"input{extension}"
        input_path.write_bytes(raw_input_bytes)
        input_info = probe_video(input_path, timeout=timeout)

        face_input = video.model_copy(update={
            "mimetype": mimetype,
            "length": video.length if video.length > 0 else input_info.length,
            "fps": video.fps if video.fps > 0 else input_info.fps,
        })

        client_cm = nullcontext(http_client) if http_client is not None else httpx.Client(timeout=timeout)
        with client_cm as client:
            face_result = FaceAnonClient(urls.face_anon, client).anonymize_video(face_input, face_options)
            face_video_path = workspace / "face_anonymized.mp4"
            face_video_path.write_bytes(decode_base64(face_result.src, "face-anonymized video"))

            extracted_audio_path = workspace / "extracted_audio.wav"
            has_audio = extract_audio_wav(input_path, extracted_audio_path, timeout=timeout)

            anonymized_audio_path: Path | None = None
            if not has_audio:
                log_info("Skipping speaker stage for silent video")
            elif is_silent_wav(extracted_audio_path):
                log_info("Audio track is silent; replacing with generated silence")
                anonymized_audio_path = workspace / "anonymized_audio.wav"
                write_silent_wav(anonymized_audio_path, input_info.length)
            else:
                audio_b64 = encode_base64(extracted_audio_path.read_bytes())
                anon_audio_b64 = SpeakerAnonClient(urls.speaker_anon, client).anonymize_audio(
                    audio_b64, speaker_options
                )
                anonymized_audio_path = workspace / "anonymized_audio.wav"
                anonymized_audio_path.write_bytes(decode_base64(anon_audio_b64, "anonymized audio"))

            output_path = workspace / "output.mp4"
            output_info = mux_video_and_audio(
                face_video_path, anonymized_audio_path, output_path, timeout=timeout
            )
            return VideoPayload(
                src=encode_base64(output_path.read_bytes()),
                mimetype="video/mp4",
                length=output_info.length,
                fps=output_info.fps,
                begin=video.begin,
                end=video.end,
            )

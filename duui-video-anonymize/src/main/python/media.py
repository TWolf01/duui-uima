"""Local FFmpeg/FFprobe media utilities for video anonymization."""

from __future__ import annotations

from array import array
import base64
import binascii
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import wave

from duui_logging import log_info


DEFAULT_MAX_MEDIA_BYTES = 500 * 1024 * 1024
DEFAULT_TOOL_TIMEOUT_SECONDS = 3600.0
SILENCE_SAMPLE_THRESHOLD = 16


@dataclass(frozen=True)
class VideoInfo:
    """Basic timing and stream information extracted via ffprobe."""

    fps: float
    length: float
    has_audio: bool


def max_media_bytes() -> int:
    raw = os.getenv("MAX_MEDIA_BYTES", str(DEFAULT_MAX_MEDIA_BYTES)).strip()
    try:
        limit = int(raw)
    except ValueError as exc:
        raise RuntimeError("MAX_MEDIA_BYTES must be a positive integer") from exc
    if limit <= 0:
        raise RuntimeError("MAX_MEDIA_BYTES must be a positive integer")
    return limit


def check_media_tools() -> None:
    """Ensure ffmpeg and ffprobe are available on PATH."""
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"Required media tool is missing: {tool}")


def decode_base64(value: str, label: str) -> bytes:
    """Decode strict Base64 media while enforcing MAX_MEDIA_BYTES."""
    limit = max_media_bytes()
    if not value or len(value) > (limit * 4 // 3) + 4:
        raise ValueError(f"{label} is empty or exceeds the {limit}-byte limit")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{label} must be valid Base64") from exc
    if not data or len(data) > limit:
        raise ValueError(f"{label} is empty or exceeds the {limit}-byte limit")
    return data


def encode_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def run_media_tool(command: list[str], timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS) -> bytes:
    """Execute an external media command (ffmpeg/ffprobe) and return stdout."""
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required media tool is missing: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{command[0]} timed out") from exc
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = stderr[-1] if stderr else "unknown error"
        raise ValueError(f"{command[0]} failed: {detail}") from exc
    return result.stdout


def _parse_fps(video_stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = video_stream.get(key)
        if not raw or str(raw) in ("0/0", "N/A"):
            continue
        try:
            num, _, den = str(raw).partition("/")
            fps = float(num) / float(den) if den else float(num)
            if math.isfinite(fps) and fps > 0:
                return fps
        except (ValueError, ZeroDivisionError):
            continue
    raise ValueError("Video has invalid frame rate or duration")


def _parse_duration(video_stream: dict, fmt: dict) -> float:
    for raw in (video_stream.get("duration"), fmt.get("duration")):
        if raw in (None, "", "N/A"):
            continue
        try:
            duration = float(raw)
            if math.isfinite(duration) and duration > 0:
                return duration
        except (TypeError, ValueError):
            continue
    raise ValueError("Video has invalid frame rate or duration")


def probe_video(path: Path, timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS) -> VideoInfo:
    """Inspect a video file with ffprobe and validate its stream metadata."""
    raw_output = run_media_tool([
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,avg_frame_rate,r_frame_rate,duration:format=duration",
        "-of", "json", str(path),
    ], timeout=timeout)
    try:
        metadata = json.loads(raw_output)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("ffprobe returned invalid JSON output") from exc

    streams = metadata.get("streams") if isinstance(metadata, dict) else None
    if not isinstance(streams, list):
        raise ValueError("ffprobe output is missing stream information")

    video_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"),
        None,
    )
    if video_stream is None:
        raise ValueError("Input has no video stream")

    fmt = metadata.get("format") if isinstance(metadata.get("format"), dict) else {}
    has_audio = any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
    return VideoInfo(
        fps=_parse_fps(video_stream),
        length=_parse_duration(video_stream, fmt),
        has_audio=has_audio,
    )


def extract_audio_wav(video_path: Path, audio_path: Path, timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS) -> bool:
    """Extract the first audio stream as 16 kHz mono WAV. Returns False for silent videos."""
    if not probe_video(video_path, timeout=timeout).has_audio:
        log_info("Video has no audio track")
        return False

    log_info("Extracting audio track as 16 kHz mono WAV")
    run_media_tool([
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", str(video_path),
        "-map", "0:a:0", "-vn",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-y", str(audio_path),
    ], timeout=timeout)
    if not audio_path.is_file() or audio_path.stat().st_size == 0:
        raise RuntimeError("Audio extraction produced no output file")
    log_info("Completed audio extraction")
    return True


def is_silent_wav(path: Path, threshold: int = SILENCE_SAMPLE_THRESHOLD) -> bool:
    """Return True if a 16-bit PCM WAV contains only digital silence."""
    with wave.open(str(path), "rb") as wav:
        samples = array("h", wav.readframes(wav.getnframes()))
    return not samples or (max(samples) < threshold and min(samples) > -threshold)


def write_silent_wav(path: Path, duration_seconds: float, sample_rate: int = 16000) -> None:
    """Write a fresh silent mono 16-bit PCM WAV with no original audio data."""
    frame_count = max(1, int(round(duration_seconds * sample_rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(bytes(frame_count * 2))


def mux_video_and_audio(
    video_path: Path,
    audio_path: Path | None,
    output_path: Path,
    timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> VideoInfo:
    """Combine the face-anonymized video with anonymized audio into an MP4.

    Never preserves the original audio track from ``video_path``.
    """
    video_info = probe_video(video_path, timeout=timeout)
    if audio_path is None:
        if video_info.has_audio:
            raise ValueError("Anonymized audio is missing for a video that contains an audio track")
        log_info("Remuxing silent video without metadata")
        run_media_tool([
            "ffmpeg", "-nostdin", "-v", "error",
            "-i", str(video_path),
            "-map", "0:v:0", "-an",
            "-c:v", "copy",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart",
            "-y", str(output_path),
        ], timeout=timeout)
        return probe_video(output_path, timeout=timeout)

    log_info("Muxing anonymized video and audio")
    run_media_tool([
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "aac",
        "-af", "apad", "-t", f"{video_info.length:.9f}",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart",
        "-y", str(output_path),
    ], timeout=timeout)
    output_info = probe_video(output_path, timeout=timeout)
    if not output_info.has_audio:
        raise ValueError("Muxed video has no anonymized audio stream")
    log_info("Completed audio muxing")
    return output_info

import asyncio
import base64
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import anyio.to_thread
from duui_logging import log_info
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "main" / "python"))
import app  # noqa: E402
import clients  # noqa: E402
import media  # noqa: E402
import pipeline  # noqa: E402


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class StartupConfigurationTest(unittest.TestCase):
    def test_missing_service_url_fails(self):
        with patch.dict(clients.os.environ, {"DUUI_FACE_ANON_URL": "http://face"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DUUI_SPEAKER_ANON_URL"):
                clients.load_service_urls()

    def test_malformed_service_url_fails(self):
        env = {"DUUI_FACE_ANON_URL": "http://face", "DUUI_SPEAKER_ANON_URL": "localhost:9716"}
        with patch.dict(clients.os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DUUI_SPEAKER_ANON_URL"):
                clients.load_service_urls()

    def test_valid_service_urls_strip_trailing_slash(self):
        env = {"DUUI_FACE_ANON_URL": "http://face:9714/", "DUUI_SPEAKER_ANON_URL": "https://speaker:9716/"}
        with patch.dict(clients.os.environ, env, clear=True):
            urls = clients.load_service_urls()
        self.assertEqual(urls.face_anon, "http://face:9714")
        self.assertEqual(urls.speaker_anon, "https://speaker:9716")

    def test_missing_media_tool_fails(self):
        with patch.object(media.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
                media.check_media_tools()

    def test_wait_for_downstream_services_retries_and_handles_404_fallback(self):
        speaker_calls = 0
        now, sleeps = [0.0], []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal speaker_calls
            if request.url.host == "face.test":
                return httpx.Response(200 if request.url.path == "/v1/typesystem" else 404)
            speaker_calls += 1
            if speaker_calls == 1:
                raise httpx.ConnectError("Connection refused", request=request)
            return httpx.Response(503 if speaker_calls == 2 else 200)

        urls = clients.ServiceUrls(face_anon="http://face.test", speaker_anon="http://speaker.test")
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            clients.wait_for_downstream_services(
                urls, http_client=client, clock=lambda: now[0],
                sleep=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
            )
        self.assertEqual((speaker_calls, sleeps), (3, [1.0, 2.0]))

    def test_wait_for_downstream_services_fails_after_30s(self):
        now, sleeps = [0.0], []
        handler = lambda req: httpx.Response(200 if req.url.host == "face.test" else 503)
        urls = clients.ServiceUrls(face_anon="http://face.test", speaker_anon="http://speaker.test")
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError, r"30s.*Speaker anonymization service: HTTP 503"):
                clients.wait_for_downstream_services(
                    urls, http_client=client, clock=lambda: now[0],
                    sleep=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
                )
        self.assertEqual(sum(sleeps), 30.0)


class OptionsParsingTest(unittest.TestCase):
    def test_all_optional_parameters_are_forwarded_to_face_and_speaker(self):
        raw_options = {
            "language": "de",
            "anon_type": "single_align",
            "anon_degree": "1.5",
            "redact_type": "blur",
            "face_type": "whole_face",
            "blur": "31",
            "pixel": "24",
            "diffusion_model": "custom/diffusion",
            "clip_model": "custom/clip",
            "seed": "42",
            "guidance": "5.5",
            "inference_steps": "30",
            "vis_input": "True",
            "height": "512",
            "width": "512",
            "hf_token": "hf_secret_123",
            "sampling_mode": "adaptive",
            "frame_interval": "3",
            "segment_duration": "7.5",
            "representative_frames": "4",
            "model_ttl_seconds": "600",
            "model_cache_size": "3",
        }
        face_options = clients.FaceAnonOptions.from_raw_options(raw_options)
        speaker_options = clients.SpeakerAnonOptions.from_raw_options(raw_options)

        self.assertEqual(speaker_options.language, "de")
        payload = clients.FaceAnonClient.build_payload(
            clients.VideoPayload(src="dmFk", length=4.0, fps=25.0, begin=1, end=9),
            face_options,
        )
        expected = {
            "anon_type": "single_align", "anon_degree": 1.5, "redact_type": "blur",
            "face_type": "whole_face", "blur": 31, "pixel": 24,
            "diffusion_model": "custom/diffusion", "clip_model": "custom/clip",
            "seed": 42, "guidance": 5.5, "inference_steps": 30, "vis_input": True,
            "height": 512, "width": 512, "hf_token": "hf_secret_123",
            "sampling_mode": "adaptive", "frame_interval": 3, "segment_duration": 7.5,
            "representative_frames": 4, "model_ttl_seconds": 600, "model_cache_size": 3,
        }
        for key, value in expected.items():
            self.assertEqual(payload[key], value)
        self.assertEqual(payload["videos"][0]["begin"], 1)
        self.assertEqual(payload["videos"][0]["end"], 9)

    def test_generative_mode_requires_hf_token(self):
        with patch.dict(clients.os.environ, {}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                clients.FaceAnonOptions.from_raw_options({"anon_type": "single_align"})
        self.assertEqual(str(ctx.exception), "hf_token is required for generative face anonymization")

    def test_redact_mode_does_not_forward_env_hf_token(self):
        with patch.dict(clients.os.environ, {"HF_TOKEN": "hf_secret"}, clear=True):
            options = clients.FaceAnonOptions.from_raw_options({"anon_type": "redact"})
        payload = clients.FaceAnonClient.build_payload(clients.VideoPayload(src="dmFk"), options)
        self.assertEqual(payload["hf_token"], "None")

    def test_invalid_options_and_language_fallback(self):
        with self.assertRaisesRegex(ValueError, "swap"):
            clients.FaceAnonOptions.from_raw_options({"anon_type": "swap", "hf_token": "tok"})
        with self.assertRaisesRegex(ValueError, "blur"):
            clients.FaceAnonOptions.from_raw_options({"blur": "-5"})
        self.assertEqual(clients.SpeakerAnonOptions.from_raw_options({"language": "xx"}).language, "en")
        self.assertEqual(clients.SpeakerAnonOptions.from_raw_options({"language": "DE"}).language, "de")


class MediaUtilitiesTest(unittest.TestCase):
    def test_decode_base64_enforces_validity_and_size(self):
        with self.assertRaisesRegex(ValueError, "Base64"):
            media.decode_base64("not-valid!!!", "video")
        with patch.dict(media.os.environ, {"MAX_MEDIA_BYTES": "4"}):
            with self.assertRaisesRegex(ValueError, "4-byte limit"):
                media.decode_base64(_b64(b"12345"), "video")

    def test_probe_video_handles_na_duration_and_zero_avg_fps(self):
        ffprobe_json = json.dumps({
            "streams": [
                {"codec_type": "video", "avg_frame_rate": "0/0", "r_frame_rate": "25/1", "duration": "N/A"},
                {"codec_type": "audio"},
            ],
            "format": {"duration": "12.5"},
        }).encode()
        with patch.object(media, "run_media_tool", return_value=ffprobe_json):
            info = media.probe_video(Path("dummy.webm"))
        self.assertEqual(info, media.VideoInfo(fps=25.0, length=12.5, has_audio=True))

    def test_silent_wav_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "silent.wav"
            media.write_silent_wav(wav_path, 0.1)
            self.assertTrue(media.is_silent_wav(wav_path))


class PipelineRestOrchestrationTest(unittest.TestCase):
    def test_pipeline_calls_face_and_speaker_rest_apis(self):
        recorded_requests: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            recorded_requests.append((str(request.url), body))
            if request.url.host == "face.test":
                return httpx.Response(200, json={
                    "output_images": [],
                    "output_videos": [{"src": _b64(b"face-anonymized-video"), "length": 3.5, "fps": 25.0, "begin": 2, "end": 7}],
                    "out_errors": [],
                })
            if request.url.host == "speaker.test":
                return httpx.Response(200, json={
                    "original_text": "hello world",
                    "anonymized_audio": _b64(b"anonymized-wav"),
                    "warning": None,
                })
            return httpx.Response(404)

        def fake_extract(video_path: Path, audio_path: Path, **_kwargs) -> bool:
            self.assertEqual(video_path.read_bytes(), b"input-video")
            audio_path.write_bytes(b"extracted-wav")
            return True

        def fake_mux(video_path: Path, audio_path: Path | None, output_path: Path, **_kwargs) -> media.VideoInfo:
            self.assertEqual(video_path.read_bytes(), b"face-anonymized-video")
            assert audio_path is not None
            self.assertEqual(audio_path.read_bytes(), b"anonymized-wav")
            output_path.write_bytes(b"final-mp4")
            return media.VideoInfo(fps=25.0, length=3.5, has_audio=True)

        urls = clients.ServiceUrls(face_anon="http://face.test", speaker_anon="http://speaker.test")
        with (
            patch.object(pipeline, "probe_video", return_value=media.VideoInfo(fps=25.0, length=3.5, has_audio=True)),
            patch.object(pipeline, "extract_audio_wav", side_effect=fake_extract),
            patch.object(pipeline, "is_silent_wav", return_value=False),
            patch.object(pipeline, "mux_video_and_audio", side_effect=fake_mux),
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
        ):
            result = pipeline.run_pipeline(
                clients.VideoPayload(src=_b64(b"input-video"), mimetype="video/webm", begin=2, end=7),
                {"anon_type": "redact", "redact_type": "blur", "blur": "15", "language": "de"},
                service_urls=urls,
                http_client=client,
            )

        self.assertEqual(result.src, _b64(b"final-mp4"))
        self.assertEqual((result.mimetype, result.length, result.fps, result.begin, result.end), ("video/mp4", 3.5, 25.0, 2, 7))
        self.assertEqual(len(recorded_requests), 2)
        face_url, face_body = recorded_requests[0]
        speaker_url, speaker_body = recorded_requests[1]
        self.assertEqual(face_url, "http://face.test/v1/process")
        self.assertEqual((face_body["anon_type"], face_body["redact_type"], face_body["blur"], face_body["hf_token"]), ("redact", "blur", 15, "None"))
        self.assertEqual(face_body["videos"][0]["src"], _b64(b"input-video"))
        self.assertEqual(speaker_url, "http://speaker.test/v1/process")
        self.assertEqual(speaker_body, {"audio": _b64(b"extracted-wav"), "options": {"language": "de"}})

    def test_silent_video_skips_speaker_rest_call(self):
        called_hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            called_hosts.append(request.url.host)
            return httpx.Response(200, json={
                "output_videos": [{"src": _b64(b"silent-face-mp4"), "length": 2.0, "fps": 30.0, "begin": 0, "end": 0}],
                "out_errors": [],
            })

        def fake_mux(video_path: Path, audio_path: Path | None, output_path: Path, **_kwargs) -> media.VideoInfo:
            self.assertIsNone(audio_path)
            output_path.write_bytes(video_path.read_bytes())
            return media.VideoInfo(fps=30.0, length=2.0, has_audio=False)

        urls = clients.ServiceUrls(face_anon="http://face.test", speaker_anon="http://speaker.test")
        with (
            patch.object(pipeline, "probe_video", return_value=media.VideoInfo(fps=30.0, length=2.0, has_audio=False)),
            patch.object(pipeline, "extract_audio_wav", return_value=False),
            patch.object(pipeline, "mux_video_and_audio", side_effect=fake_mux),
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
        ):
            result = pipeline.run_pipeline(
                clients.VideoPayload(src=_b64(b"silent-video"), mimetype="video/mp4"),
                {},
                service_urls=urls,
                http_client=client,
            )

        self.assertEqual(called_hosts, ["face.test"])
        self.assertEqual(result.src, _b64(b"silent-face-mp4"))
        self.assertGreater(result.length, 0)

    def test_upstream_errors_redact_hf_token(self):
        secret = "hf_super_secret_token"

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"output_videos": [], "out_errors": [f"Auth failed for {secret}"]})

        urls = clients.ServiceUrls(face_anon="http://face.test", speaker_anon="http://speaker.test")
        with (
            patch.object(pipeline, "probe_video", return_value=media.VideoInfo(fps=25.0, length=1.0, has_audio=True)),
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                pipeline.run_pipeline(
                    clients.VideoPayload(src=_b64(b"input-video"), mimetype="video/mp4"),
                    {"anon_type": "single_align", "hf_token": secret},
                    service_urls=urls,
                    http_client=client,
                )

        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))


class FastApiEndpointsAndLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_checks_downstream_health(self):
        env = {"DUUI_FACE_ANON_URL": "http://face.test", "DUUI_SPEAKER_ANON_URL": "http://speaker.test"}
        with patch.dict(clients.os.environ, env, clear=True), patch.object(app, "check_media_tools"):
            with patch.object(app, "wait_for_downstream_services") as wait_mock:
                async with app.lifespan(app.app):
                    pass
            wait_mock.assert_called_once_with(clients.ServiceUrls("http://face.test", "http://speaker.test"))

    async def test_metadata_endpoints(self):
        transport = httpx.ASGITransport(app=app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            self.assertEqual((await client.get("/v1/health")).json(), {"status": "ok"})
            self.assertEqual((await client.get("/v1/documentation")).json()["annotator_name"], "duui-video-anonymize")
            self.assertEqual((await client.get("/v1/details/input_output")).json(), {
                "inputs": ["org.texttechnologylab.annotation.type.Video"],
                "outputs": ["org.texttechnologylab.annotation.type.Video"],
            })
            self.assertIn("org.texttechnologylab.annotation.type.Video", (await client.get("/v1/typesystem")).text)
            self.assertIn("function serialize", (await client.get("/v1/communication_layer")).text)

    async def test_concurrent_requests_collect_isolated_logs(self):
        barrier = threading.Barrier(2)
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        limiter.total_tokens = 2

        def fake_pipeline(video: clients.VideoPayload, _options: dict) -> clients.VideoPayload:
            tag = base64.b64decode(video.src).decode("ascii")
            log_info(f"Processing {tag}")
            barrier.wait(timeout=10)
            return clients.VideoPayload(
                src=_b64(f"out:{tag}".encode("ascii")), mimetype="video/mp4",
                length=1.0, fps=25.0, begin=video.begin, end=video.end,
            )

        try:
            transport = httpx.ASGITransport(app=app.app)
            with patch.object(app, "run_pipeline", side_effect=fake_pipeline):
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    responses = await asyncio.wait_for(asyncio.gather(
                        client.post("/v1/process", headers={"DUUI-Log-Collect": "true"}, json={"video": {"src": _b64(b"req-1")}, "options": []}),
                        client.post("/v1/process", headers={"DUUI-Log-Collect": "true"}, json={"video": {"src": _b64(b"req-2")}, "options": {}}),
                    ), timeout=20)
        finally:
            limiter.total_tokens = original_tokens

        for tag, response in zip(("req-1", "req-2"), responses):
            other = "req-2" if tag == "req-1" else "req-1"
            self.assertEqual(response.status_code, 200)
            self.assertEqual(base64.b64decode(response.json()["video"]["src"]).decode("ascii"), f"out:{tag}")
            messages = [r["message"] for r in json.loads(response.headers["DUUI-Logs"])]
            self.assertIn(f"Processing {tag}", messages)
            self.assertFalse(any(other in m for m in messages))

    async def test_error_status_mapping(self):
        transport = httpx.ASGITransport(app=app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad = await client.post("/v1/process", headers={"DUUI-Log-Collect": "true"}, json={"video": "secret-payload"})
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn("secret-payload", bad.text)
            self.assertNotIn("secret-payload", bad.headers["DUUI-Logs"])

            with patch.object(app, "run_pipeline", side_effect=RuntimeError("upstream 500")):
                upstream = await client.post("/v1/process", json={"video": {"src": _b64(b"video")}, "options": {}})
            self.assertEqual(upstream.status_code, 502)
            self.assertEqual(upstream.json(), {"detail": "upstream 500"})

            with patch.object(app, "run_pipeline", side_effect=OSError("disk error")):
                internal = await client.post("/v1/process", headers={"DUUI-Log-Collect": "true"}, json={"video": {"src": _b64(b"video")}, "options": {}})
            self.assertEqual(internal.status_code, 500)
            self.assertEqual(internal.json(), {"detail": "Internal video processing error"})
            records = json.loads(internal.headers["DUUI-Logs"])
            self.assertTrue(any("OSError: disk error" in (r.get("stacktrace") or "") for r in records))


if __name__ == "__main__":
    unittest.main()

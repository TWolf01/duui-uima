# Video Anonymization DUUI (`duui-video-anonymize`)

DUUI component for anonymizing faces and voices in MP4 or WebM videos. It orchestrates
[`duui-face_anon`](../duui-face_anon) and
[`duui-speaker-anonymization`](../duui-speaker-anonymization) directly from Python via
REST API calls (`httpx`) paired with local `ffmpeg`/`ffprobe` media handling:

1. Validate options and probe the input video.
2. Call `duui-face_anon` (`POST /v1/process`) to anonymize faces.
3. Extract the audio track from the input as 16 kHz mono WAV (if present).
4. Call `duui-speaker-anonymization` (`POST /v1/process`) to anonymize the voice (or replace digital silence with generated silence).
5. Mux the face-anonymized video and anonymized voice into an MP4 (`video/mp4`) with container metadata stripped.

## Configuration & Parameters

### Required Environment Variables

| Variable | Description |
|---|---|
| `DUUI_FACE_ANON_URL` | Explicit HTTP(S) base URL of the running `duui-face_anon` service |
| `DUUI_SPEAKER_ANON_URL` | Explicit HTTP(S) base URL of the running `duui-speaker-anonymization` service |

On startup, the service verifies that both downstream services respond (`GET /v1/health`, falling back to `GET /v1/typesystem` on `404`), retrying with backoff and failing after 30 seconds.

Optional environment variables:
- `DUUI_FACE_MODE` (default: `redact`)
- `DUUI_REDACT_TYPE` (default: `black`)
- `DUUI_LANGUAGE` (default: `en`)
- `HF_TOKEN` (default: empty; required when `anon_type` is not `redact`)
- `MAX_MEDIA_BYTES` (default: 500 MiB)
- `DUUI_REQUEST_TIMEOUT` (default: `3600` seconds)

### DUUI Parameters

Pass parameters via `DUUIRemoteDriver.Component.withParameter(key, value)`:

- **Speaker**: `language` (`en`, `de`, `fr`, `it`, `es`, `pt`, `nl`, `pl`, `ru`; falls back to the CAS document language, then `DUUI_LANGUAGE`, and unsupported values fall back to `en`)
- **Face**: `anon_type` (`redact`, `single_align`, `multiple_align`), `redact_type` (`blur`, `black`, `pixel`), `face_type`, `blur`, `pixel`, `anon_degree`, `hf_token`, `diffusion_model`, `clip_model`, `seed`, `guidance`, `inference_steps`, `vis_input`, `height`, `width`, `sampling_mode` (`uniform`, `adaptive`), `frame_interval`, `segment_duration`, `representative_frames`, `model_ttl_seconds`, `model_cache_size`

## Build & Run

From `duui-video-anonymize`:

```bash
docker build -t duui-video-anonymize -f src/main/docker/Dockerfile .
docker run --rm -p 9714:9714 \
  -e DUUI_FACE_ANON_URL=http://face-anon:9714 \
  -e DUUI_SPEAKER_ANON_URL=http://speaker-anon:9714 \
  duui-video-anonymize
```

(Use `--network host` or host-routable addresses if the downstream services run directly on the host.)

Standard DUUI endpoints:
- `GET /v1/typesystem`
- `GET /v1/communication_layer`
- `GET /v1/documentation`
- `GET /v1/details/input_output`
- `GET /v1/health`
- `POST /v1/process`

### Use within DUUI

Add this component to a `DUUIComposer` configured with a JSON Lua context (see [VideoAnonComponentTest.java](src/test/java/org/texttechnologylab/duui/videoanon/VideoAnonComponentTest.java) for a complete example):

```java
composer.add(new DUUIRemoteDriver.Component("http://localhost:9714")
    .withName("video-anonymization")
    .withParameter("anon_type", "redact")
    .withParameter("redact_type", "black")
    .withParameter("language", "en")
    .withTargetView("output")
    .build().withTimeout(7200));
```

## Input and Output

| Direction | CAS view | Data |
|---|---|---|
| Input | `_InitialView` | Base64 MP4 or WebM in `org.texttechnologylab.annotation.type.Video.src` |
| Output | Target view | Base64 MP4 in `org.texttechnologylab.annotation.type.Video` with `mimetype="video/mp4"` |

## Tests

Run Python unit tests:

```bash
python3 -m unittest discover -s src/test/python
```

The [Java integration test](src/test/java/org/texttechnologylab/duui/videoanon/VideoAnonComponentTest.java) sends `src/test/resources/videos/hope.webm` to the running component (`http://localhost:9714` by default), verifies the output MP4 (`avc1` video and `mp4a` audio tracks), and saves it to `target/test-output/video-anonymized.mp4`. Run it with all three services running:

```bash
DUUI_RUN_INTEGRATION=true mvn -q -Dtest=VideoAnonComponentTest test
```

Override the service URL with `DUUI_VIDEO_ANON_URL` if it is not running on `http://localhost:9714`.

## Cite

If you use this component, please cite DUUI:

Alexander Leonhardt, Giuseppe Abrami, Daniel Baumartz and Alexander Mehler.
(2023). “Unlocking the Heterogeneous Landscape of Big Data NLP with DUUI.”
Findings of the Association for Computational Linguistics: EMNLP 2023,
385–399. [Paper](https://aclanthology.org/2023.findings-emnlp.29).

```bibtex
@inproceedings{Leonhardt:et:al:2023,
  title     = {Unlocking the Heterogeneous Landscape of Big Data {NLP} with {DUUI}},
  author    = {Leonhardt, Alexander and Abrami, Giuseppe and Baumartz, Daniel and Mehler, Alexander},
  booktitle = {Findings of the Association for Computational Linguistics: EMNLP 2023},
  year      = {2023},
  publisher = {Association for Computational Linguistics},
  url       = {https://aclanthology.org/2023.findings-emnlp.29},
  pages     = {385--399}
}

@misc{wolf2026duuivideoanonymize,
  author       = {Wolf, Tim},
  title        = {Video Anonymization as {DUUI} Component},
  year         = {2026},
  howpublished = {\url{https://github.com/texttechnologylab/duui-uima/tree/main/duui-video-anonymize}}
}
```

This component is distributed under the repository's [AGPL-3.0 license](../LICENSE).

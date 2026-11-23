"""ASR配置、缓存和隔离边界；真实识别另在CPU容器中验收。"""

import hashlib
import io
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from wiki_app import asr, inference_server
from wiki_app.config import get_settings


def test_continuous_speech_is_hard_capped_without_overlapping_audio(configure):
    settings = get_settings()
    windows = list(asr.bounded_regions([(0, 59 * asr.SAMPLE_RATE)], 59 * asr.SAMPLE_RATE, settings))
    assert windows == [(0, 30 * asr.SAMPLE_RATE), (30 * asr.SAMPLE_RATE, 59 * asr.SAMPLE_RATE)]
    gapped = list(asr.bounded_regions([(16000, 32000), (40000, 56000)], 64000, settings))
    assert gapped[0][1] <= gapped[1][0]
    assert gapped[0][0] == 13600
    assert gapped[1][1] == 61600


def test_recognizer_and_vad_use_cpu_and_public_parameters(configure, monkeypatch, tmp_path):
    configure(models={"asr_threads": 3, "asr_vad_threshold": 0.7, "asr_language": "en",
                      "asr_max_speech_seconds": 15.0})
    assets = []
    for name in ["model.int8.onnx", "tokens.txt", "silero_vad.onnx"]:
        path = tmp_path / name
        path.write_bytes(b"fixture")
        assets.append((name, "", "", path))
    monkeypatch.setattr(asr, "model_assets", lambda _: assets)
    recognize = MagicMock()
    config = SimpleNamespace(silero_vad=SimpleNamespace(window_size=512))
    vad = MagicMock()
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(
        OfflineRecognizer=SimpleNamespace(from_sense_voice=recognize),
        VadModelConfig=lambda: config, VoiceActivityDetector=vad))
    asr.SenseVoiceASR()
    assert recognize.call_args.kwargs["provider"] == "cpu"
    assert recognize.call_args.kwargs["num_threads"] == 3
    assert recognize.call_args.kwargs["language"] == "en"
    assert config.silero_vad.threshold == 0.7
    assert config.silero_vad.max_speech_duration == 15.0
    assert config.num_threads == 1 and config.provider == "cpu"
    assert config.sample_rate == 16000


def test_asset_download_resumes_and_checks_hash_without_replacing_on_failure(monkeypatch, tmp_path):
    content = b"verified-model-content"
    expected = hashlib.sha256(content).hexdigest()
    target = tmp_path / "model.onnx"
    partial = target.with_suffix(".onnx.partial")
    partial.write_bytes(content[:5])
    monkeypatch.setattr(asr, "model_assets", lambda _: [("model.onnx", "https://example.test/model", expected, target)])
    monkeypatch.setattr(asr, "get_settings", lambda: SimpleNamespace(
        downloader_retries=0, model_download_timeout_seconds=1))

    def resume(request, timeout):
        assert request.get_header("Range") == "bytes=5-"
        response = io.BytesIO(content[5:])
        response.status, response.headers = 206, {"Content-Range": f"bytes 5-{len(content)-1}/{len(content)}"}
        return response

    monkeypatch.setattr(asr, "urlopen", resume)
    assert asr.prepare_assets()[0]["sha256"] == expected
    assert target.read_bytes() == content and not partial.exists()
    # 损坏下载不能用新文件覆盖已有缓存；后续仍可重新准备。
    target.write_bytes(b"old-cache")

    def invalid(*args, **kwargs):
        response = io.BytesIO(b"invalid")
        response.status, response.headers = 200, {}
        return response

    monkeypatch.setattr(asr, "urlopen", invalid)
    with pytest.raises(RuntimeError, match="ASR模型准备失败"):
        asr.prepare_assets()
    assert target.read_bytes() == b"old-cache"


def test_asr_service_skips_gpu_lock_and_reports_media_errors(configure, monkeypatch, tmp_path):
    from wiki_app.integrations import resources

    gpu = MagicMock()
    monkeypatch.setattr(resources, "gpu_slot", gpu)
    assert inference_server.inference_slot("asr") is inference_server.asr_slot
    gpu.assert_not_called()
    inference_server.inference_slot("ocr")
    gpu.assert_called_once()
    monkeypatch.setenv("INFERENCE_KIND", "asr")
    (tmp_path / "sample.wav").write_bytes(b"fixture")
    monkeypatch.setattr(inference_server, "run_task", lambda *_: (1, "", "decode_failed"))
    with TestClient(inference_server.app) as client:
        health = client.get("/healthz").json()
        assert health["device"] == "cpu" and health["model"] == "SenseVoiceSmall-INT8"
        result = client.post("/infer", json={"storage_key": "sample.wav"})
        assert result.status_code == 503 and "显卡" not in result.json()["detail"]
        assert client.post("/infer", json={"storage_key": "../private"}).status_code == 400

        def timeout(*_):
            raise subprocess.TimeoutExpired("test", 1)

        monkeypatch.setattr(inference_server, "run_task", timeout)
        assert client.post("/infer", json={"storage_key": "sample.wav"}).status_code == 504


def test_asr_invalid_parameters_fail_before_model_load(configure):
    configure(models={"asr_max_speech_seconds": 31.0})
    with pytest.raises(ValueError, match="models.asr_max_speech_seconds"):
        get_settings()

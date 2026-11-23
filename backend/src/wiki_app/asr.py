"""SenseVoice INT8 + Silero VAD：只读取本地媒体，时间戳为带余量的VAD段级范围。"""

import hashlib
import logging
import re
import subprocess
import time
from pathlib import Path
from urllib.request import Request, urlopen

from wiki_app.config import get_settings
from wiki_app.errors import AppError

logger = logging.getLogger(__name__)
SAMPLE_RATE = 16000  # 模型协议要求16kHz单声道，不随部署调参。


def model_assets(settings):
    """使用内容哈希隔离缓存修订，新模型不覆盖旧文件或原Whisper卷。"""
    return [
        (name, url, sha, Path(settings.asr_cache_dir) / sha / name)
        for name, url, sha in (
            ("model.int8.onnx", settings.asr_model_url, settings.asr_model_sha256),
            ("tokens.txt", settings.asr_tokens_url, settings.asr_tokens_sha256),
            ("silero_vad.onnx", settings.asr_vad_url, settings.asr_vad_sha256),
        )
    ]


def sha256(path):
    with path.open("rb") as stream:
        # Python3.11+标准库流式校验，不把大权重一次性读入内存。
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare_assets():
    """仅准备命令联网；中断可续传，校验通过后原子替换正式缓存。"""
    settings = get_settings()
    assets = []
    for name, url, expected, path in model_assets(settings):
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or sha256(path) != expected:
            partial = path.with_suffix(path.suffix + ".partial")
            for attempt in range(settings.downloader_retries + 1):
                if partial.is_file() and sha256(partial) == expected:
                    partial.replace(path)
                    break
                offset = partial.stat().st_size if partial.exists() else 0
                try:
                    request = Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
                    with urlopen(request, timeout=settings.model_download_timeout_seconds) as source:
                        # 仅服务器确认同一起点时续传，不能拼接完整200响应。
                        resumed = (source.status == 206 and offset and
                                   source.headers.get("Content-Range", "").startswith(f"bytes {offset}-"))
                        with partial.open("ab" if resumed else "wb") as output:
                            while chunk := source.read(1024 * 1024):
                                output.write(chunk)
                        length = int(source.headers.get("Content-Length", 0))
                        if length and partial.stat().st_size < length + (offset if resumed else 0):
                            raise OSError("模型下载提前结束，保留部分文件供续传")
                    if sha256(partial) != expected:
                        partial.unlink(missing_ok=True)
                        raise ValueError("模型SHA-256不匹配")
                    partial.replace(path)
                    break
                except (OSError, ValueError):
                    if attempt == settings.downloader_retries:
                        raise RuntimeError(f"ASR模型准备失败：{name}；请重试模型准备命令。") from None
                    logger.warning("ASR资源下载重试 file=%s attempt=%d", name, attempt + 1)
        assets.append({"file": name, "bytes": path.stat().st_size, "sha256": expected})
    return assets


def bounded_regions(regions, duration_samples, settings):
    """VAD的最长段配置并非硬保证；明确拆段并将余量限制在相邻间隙内。"""
    cap = int(settings.asr_max_speech_seconds * SAMPLE_RATE)
    parts = [(start, min(last, start + cap)) for first, last in regions
             for start in range(first, last, cap)]
    for index, (first, last) in enumerate(parts):
        left = (parts[index - 1][1] + first) // 2 if index else 0
        right = (last + parts[index + 1][0]) // 2 if index + 1 < len(parts) else duration_samples
        yield (max(left, first - int(settings.asr_padding_before_seconds * SAMPLE_RATE)),
               min(right, last + int(settings.asr_padding_after_seconds * SAMPLE_RATE), duration_samples))


class SenseVoiceASR:
    def __init__(self):
        import sherpa_onnx as sherpa

        self.settings = settings = get_settings()
        files = {name: path for name, _, _, path in model_assets(settings)}
        if not all(path.is_file() for path in files.values()):
            raise RuntimeError("缺少ASR权重，请先运行模型准备命令；推理任务不会自动联网下载。")
        self.recognizer = sherpa.OfflineRecognizer.from_sense_voice(
            model=str(files["model.int8.onnx"]), tokens=str(files["tokens.txt"]),
            num_threads=settings.asr_threads, language=settings.asr_language,
            use_itn=settings.asr_use_itn, provider="cpu",
        )
        config = sherpa.VadModelConfig()
        config.silero_vad.model = str(files["silero_vad.onnx"])
        config.silero_vad.threshold = settings.asr_vad_threshold
        config.silero_vad.min_speech_duration = settings.asr_min_speech_seconds
        config.silero_vad.min_silence_duration = settings.asr_min_silence_seconds
        config.silero_vad.max_speech_duration = settings.asr_max_speech_seconds
        config.num_threads, config.sample_rate, config.provider = settings.asr_vad_threads, SAMPLE_RATE, "cpu"
        self.vad = sherpa.VoiceActivityDetector(config, buffer_size_in_seconds=settings.asr_max_speech_seconds * 3)
        self.window_size = config.silero_vad.window_size

    def transcribe(self, path):
        """解码不裁剪时间线；VAD/ASR只接收本地PCM，不下载远程媒体。"""
        import numpy as np

        started = time.monotonic()
        decoded = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-i", str(path), "-vn", "-t", str(self.settings.max_media_minutes * 60 + 1),
            "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "f32le", "-",
        ], capture_output=True, timeout=self.settings.media_command_timeout_seconds, check=False)
        if decoded.returncode:
            raise AppError("文件无法解码，可能损坏或编码不受支持。", "decode_failed")
        audio = np.frombuffer(decoded.stdout, dtype=np.float32)
        decode_seconds = time.monotonic() - started
        if len(audio) > self.settings.max_media_minutes * 60 * SAMPLE_RATE:
            raise AppError("素材超过配置的时长上限，请拆分后上传。", "media_limit")
        if not len(audio):
            raise AppError("没有可读取的音轨。", "decode_failed")
        regions = []
        self.vad.reset()

        def drain():
            while not self.vad.empty():
                item = self.vad.front
                regions.append((int(item.start), int(item.start) + len(item.samples)))
                self.vad.pop()

        for offset in range(0, len(audio), self.window_size):
            self.vad.accept_waveform(audio[offset:offset + self.window_size])
            drain()
        self.vad.flush()
        drain()
        vad_seconds = time.monotonic() - started - decode_seconds
        segments, languages = [], set()
        for first, last in bounded_regions(regions, len(audio), self.settings):
            stream = self.recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio[first:last])
            self.recognizer.decode_stream(stream)
            result = stream.result
            if not result.text.strip():
                continue
            segments.append({"text": result.text.strip(), "start": first / SAMPLE_RATE,
                             "end": last / SAMPLE_RATE, "speaker": None})
            match = re.search(r"<\|(zh|en|ja|ko|yue)\|>", result.lang)
            if match:
                languages.add(match.group(1))
        logger.info("ASR完成 model=%s decode=%.3fs vad=%.3fs total=%.3fs segments=%d",
                    self.settings.asr_model, decode_seconds, vad_seconds,
                    time.monotonic() - started, len(segments))
        total_seconds = time.monotonic() - started
        return {"segments": segments, "language": (next(iter(languages)) if len(languages) == 1
                else "mixed" if languages else "auto"), "model": self.settings.asr_model,
                "timestamp_kind": "padded_vad_segment",
                "timings": {"decode_seconds": decode_seconds, "vad_seconds": vad_seconds,
                            "asr_seconds": total_seconds - decode_seconds - vad_seconds,
                            "total_seconds": total_seconds}}

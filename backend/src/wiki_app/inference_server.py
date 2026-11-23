"""一次性模型子进程：OCR持有GPU锁，CPU转写使用服务内串行槽位。"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations.storage import storage_path

app = FastAPI(title="Local inference", docs_url=None, redoc_url=None)
logger = logging.getLogger(__name__)
# 单个CPU转写服务串行加载模型，避免并发长音频耗尽Docker内存。
asr_slot = threading.Lock()


def inference_slot(kind):
    if kind == "asr":
        return asr_slot
    # ASR不导入数据库驱动，也不等待OCR的GPU锁。
    from wiki_app.integrations.resources import gpu_slot

    return gpu_slot()


def run_task(kind, storage_key):
    """容器内每次任务有独立进程组；超时连同FFmpeg等子孙进程一起停止。"""
    with subprocess.Popen(
        [sys.executable, "-m", "wiki_app.inference_task", kind, storage_key],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=get_settings().inference_timeout_seconds)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.communicate()
            raise
        return process.returncode, stdout, stderr


class InferenceInput(BaseModel):
    storage_key: str = Field(min_length=1, max_length=300)


@app.get("/healthz")
def health():
    """只报告服务就绪，不在健康检查中占用显存加载模型。"""
    kind = os.environ.get("INFERENCE_KIND", "")
    return {"status": "ready", "kind": kind,
            "device": "cpu" if kind == "asr" else get_settings().inference_device,
            "model": get_settings().asr_model if kind == "asr" else ""}


@app.post("/infer")
def infer(data: InferenceInput, x_request_id: str = Header(default="")):
    """使用相同请求 ID 关联本地 Worker 与容器日志；UUID 标准化防止日志注入。"""
    try:
        request_id = UUID(x_request_id).hex
    except ValueError:
        request_id = uuid4().hex
    try:
        path = storage_path(data.storage_key)
    except AppError as exc:
        raise HTTPException(400, exc.message) from exc
    if not path.is_file():
        logger.warning("共享文件不存在 request_id=%s storage_key=%s resolved_path=%s",
                       request_id, data.storage_key, path)
        raise HTTPException(404, "文件不存在")
    kind = os.environ.get("INFERENCE_KIND", "")
    if kind not in ("ocr", "asr"):
        raise HTTPException(503, "未配置推理类型")
    started = time.monotonic()
    logger.info("等待推理槽位 request_id=%s kind=%s storage_key=%s",
                request_id, kind, data.storage_key)
    # 槽位覆盖子进程存活期；HTTP断开不会让下一个任务提前加载模型。
    with inference_slot(kind):
        logger.info("开始推理 request_id=%s kind=%s", request_id, kind)
        try:
            code, stdout, stderr = run_task(kind, data.storage_key)
            if code:
                logger.error("推理子进程失败 request_id=%s kind=%s exit_code=%d stderr=%s",
                             request_id, kind, code, stderr[-4000:])
                message = ("转写失败，请检查音轨、ASR缓存和容器日志" if kind == "asr"
                           else "OCR推理失败，请检查容器和显卡环境")
                raise HTTPException(503, message)
            output = json.loads(stdout)
            # 子进程仅输出JSON，阶段计时在主服务日志汇总，避免成功时stderr被丢弃后无从排查。
            logger.info("推理完成 request_id=%s kind=%s segments=%d elapsed=%.2fs timings=%s",
                        request_id, kind, len(output.get("segments", [])),
                        time.monotonic() - started, output.get("timings", {}))
            return output
        except subprocess.TimeoutExpired as exc:
            logger.warning("推理超时 request_id=%s kind=%s", request_id, kind)
            raise HTTPException(504, "推理超时") from exc
        except json.JSONDecodeError as exc:
            logger.error("模型返回无效JSON request_id=%s kind=%s", request_id, kind)
            raise HTTPException(503, "模型返回格式异常，请检查容器日志") from exc


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(app, host=settings.container_host, port=settings.model_http_port)

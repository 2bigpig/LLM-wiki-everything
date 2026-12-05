"""已知规格可用于本地预算；未公开的独立输入上限保持为空。"""

import json
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic, time
from urllib.parse import quote, urlsplit

from httpx import HTTPError
from pydantic import BaseModel, ConfigDict, Field

from wiki_app.config import MAX_LLM_OUTPUT_TOKENS, get_settings
from wiki_app.errors import AppError

_CATALOG = Path(__file__).with_name("model-limits.json")
_UPSTREAM = "https://models.dev/api.json"
# 目录只用于相同服务。自定义网关和本地部署的限制可能与上游原厂不同。
_HOSTS = {
    "api.openai.com": "openai", "api.deepseek.com": "deepseek", "api.anthropic.com": "anthropic",
    "generativelanguage.googleapis.com": "google", "open.bigmodel.cn": "zhipuai", "api.z.ai": "zai",
    "dashscope.aliyuncs.com": "alibaba-cn", "dashscope-intl.aliyuncs.com": "alibaba",
    "api.moonshot.cn": "moonshotai-cn", "api.moonshot.ai": "moonshotai", "ark.cn-beijing.volces.com": "volcengine",
    "api.minimax.io": "minimax", "api.minimax.cn": "minimax-cn", "api.siliconflow.cn": "siliconflow",
    "tokenhub.tencentmaas.com": "tencent-tokenhub", "api.mistral.ai": "mistral", "api.x.ai": "xai",
}
_FIELDS = ("input", "output", "context")
_native = OrderedDict()
_native_lock = Lock()
_MAX_CATALOG_BYTES = 20 * 1024 * 1024


class TokenLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: int | None = Field(None, ge=1, strict=True)
    output: int | None = Field(None, ge=16, le=MAX_LLM_OUTPUT_TOKENS, strict=True)
    context: int | None = Field(None, ge=32, strict=True)


@lru_cache(maxsize=1)
def bundled():
    return json.loads(_CATALOG.read_text(encoding="utf-8"))["models"]


@lru_cache(maxsize=4)
def read_cache(path, revision):
    return json.loads(path.read_text(encoding="utf-8"))


def catalog():
    path = get_settings().data_dir / "models-token-limits.json"
    try:
        return read_cache(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return bundled()


def positive_limits(values):
    return {field: values[field] for field in _FIELDS
            if type(values.get(field)) is int and 0 < values[field] <= 100_000_000}


def refresh_catalog():
    """只请求公开规格地址，不发送密钥或用户资料；失败时沿用最后一份快照。"""
    from tempfile import NamedTemporaryFile

    from .runtime import client

    with client() as http, http.stream("GET", _UPSTREAM, headers={"User-Agent": "Mozilla/5.0"},
                                      timeout=get_settings().model_management.probe_timeout_seconds) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content += chunk
            if len(content) > _MAX_CATALOG_BYTES:
                raise ValueError("模型目录超过大小限制")
    data = json.loads(content)
    selected = {}
    for key in set(_HOSTS.values()) | {"azure"}:
        models = data.get(key, {}).get("models", {})
        selected[key] = {name: positive_limits(model.get("limit") or {}) for name, model in models.items()}
    if not selected["openai"] or not selected["deepseek"]:
        raise ValueError("模型目录缺少主要厂商")
    target = get_settings().data_dir / "models-token-limits.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as file:
        json.dump(selected, file, ensure_ascii=False)
        temporary = Path(file.name)
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def native_limits(connection, key, model):
    from .runtime import client

    protocol = connection["protocol"]
    raw_id = model.removeprefix("models/") if protocol == "google" else model
    model_id = quote(raw_id, safe="")
    base = connection["base_url"].rstrip("/")
    headers = {"Authorization": "Bearer " + key} if key else {}
    if protocol == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        endpoint = base.removesuffix("/v1") + "/v1/models/" + model_id
        mapping = {"input": "max_input_tokens", "output": "max_tokens"}
    elif protocol == "google":
        headers = {"x-goog-api-key": key}
        endpoint = base.removesuffix("/v1beta") + "/v1beta/models/" + model_id
        mapping = {"input": "inputTokenLimit", "output": "outputTokenLimit"}
    elif protocol in ("openai", "deepseek"):
        endpoint = base + "/models/" + model_id
        mapping = {"input": "max_input_tokens", "output": "max_output_tokens", "context": "context_length"}
    else:
        return {}
    with client() as http:
        response = http.get(endpoint, headers=headers, timeout=get_settings().model_management.probe_timeout_seconds)
        response.raise_for_status()
    data = response.json()
    return positive_limits({field: data.get(name) for field, name in mapping.items()})


def cache_key(connection, model):
    return connection["id"], connection["endpoint_version"], connection["base_url"], model


def inspect(connection, model, *, key="", online=False):
    if online:
        try:
            limits = native_limits(connection, key, model)
            if limits:
                with _native_lock:
                    cache_id = cache_key(connection, model)
                    _native[cache_id] = (monotonic() + 1800, limits)
                    _native.move_to_end(cache_id)
                    if len(_native) > 512:
                        _native.popitem(last=False)
        except (ValueError, TypeError, AttributeError, OSError, HTTPError):
            pass  # 许多兼容接口只公开模型 ID，目录与部署覆盖仍可用。
        path = get_settings().data_dir / "models-token-limits.json"
        try:
            if not path.exists() or time() - path.stat().st_mtime > 86400:
                refresh_catalog()
        except (ValueError, TypeError, AttributeError, OSError, HTTPError):
            pass
    return resolve(connection, model)


def resolve(connection, model, overrides=None, previous=None):
    base = urlsplit(connection["base_url"])
    provider = _HOSTS.get(base.hostname)
    model_id = model.removeprefix("models/") if provider == "google" else model
    registered = catalog().get(provider, {}).get(model_id, {})
    with _native_lock:
        expiry, actual = _native.get(cache_key(connection, model), (0, {}))
    if expiry < monotonic():
        actual = {}
    values, origins = {}, {}
    old = previous or {}
    for field in _FIELDS:
        if field in actual:
            values[field], origins[field] = actual[field], "provider"
        elif old.get("origins", {}).get(field) == "provider":
            values[field], origins[field] = old["limits"][field], "provider"
        elif field in registered:
            values[field], origins[field] = registered[field], "catalog"
    # 官方协议硬限制优先于通用目录。
    if provider == "deepseek":
        values["output"], origins["output"] = min(values.get("output", 393_216), 393_216), "provider"
    if overrides:
        for field, value in overrides.model_dump(exclude_none=True).items():
            if field in values and value > values[field]:
                raise AppError(f"部署的{FIELD_NAMES[field]}不能超过已知上限 {values[field]:,} Tokens。", "model_token_limit")
            values[field], origins[field] = value, "manual"
    return {"limits": values, "origins": origins, "shared_context": connection["protocol"] != "google"}


FIELD_NAMES = {"input": "最大输入", "output": "最大输出", "context": "上下文窗口"}

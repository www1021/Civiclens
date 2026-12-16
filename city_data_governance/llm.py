"""模型适配层（P4 第二步；云端模型可选接入 2026-10-26）。

统一封装两类端点，为上层 RAG/Agent 提供稳定接口：

- **本机 Ollama**（默认）：原生 ``/api/chat``、``/api/embed``，数据不出本机；
- **云端 OpenAI 兼容端点**：DeepSeek / 通义千问（DashScope），``/chat/completions``。

能力：

- ``chat`` / ``chat_stream``：对话（含流式）；
- ``chat_json``：结构化 JSON 输出（Ollama ``format=json`` / 云端
  ``response_format={"type":"json_object"}``，返回解析后的对象）；
- ``embed``：向量化。**始终走本机 Ollama**——云端只影响生成，不把材料整库送去建索引；
- ``health``：配置/就绪状态（云端不主动发请求，只校验密钥与本机回退是否就绪）。

一个环境变量切换模型：``CITY_LLM_PROVIDER=ollama|deepseek|dashscope``。
云端调用失败（网络、鉴权、空回答、JSON 不合法）时自动回退本机 ``qwen2.5:7b``，
回退事实通过 ``meta_out`` 回传给调用方（RAG/Agent 会写进结果与审计），不静默替换。

环境变量：

- ``CITY_LLM_ENABLED``：``0``/``false`` 关闭全部模型能力（默认开启）；
- ``CITY_LLM_PROVIDER``：``ollama``（默认）/ ``deepseek`` / ``dashscope``（别名 ``tongyi``）
  / ``vllm``（独立推理服务，OpenAI 兼容，支持连续批处理；别名 ``inference``）；
- ``CITY_LLM_BASE_URL`` / ``CITY_LLM_MODEL``：覆盖所选 provider 的默认端点/模型；
- ``CITY_LLM_API_KEY``：通用密钥；也可用 ``DEEPSEEK_API_KEY`` / ``DASHSCOPE_API_KEY``；
- ``CITY_LLM_FALLBACK``：``1``（默认）云端失败回退本机；``0`` 关闭；
- ``CITY_LLM_FALLBACK_BASE_URL`` / ``CITY_LLM_FALLBACK_MODEL``：回退端点与模型；
- ``CITY_EMBED_MODEL``：向量模型（默认 ``bge-m3``，始终本地）；
- ``CITY_LLM_TIMEOUT`` / ``CITY_EMBED_TIMEOUT``；
- ``CITY_LLM_MAX_RETRIES``：云端/模型接口瞬时失败的重试次数（默认 2，即最多 3 次尝试，
  仅对超时、连接错误、408/429/5xx 重试；401/403/400 不重试，避免放大错误与费用）；
- ``CITY_LLM_MAX_CONCURRENCY`` / ``CITY_EMBED_MAX_CONCURRENCY``：单进程内同时发往
  模型/向量端点的最大并发数（默认 0 不限制；多人部署用来保护云端配额与本机 Ollama）；

设计约束：

- **默认只连本机**（``127.0.0.1:11434``），云端必须显式设置 ``CITY_LLM_PROVIDER``；
  启用云端后检索到的材料原文会发送到外部服务，需先脱敏并获审批。
- **本机请求绕过系统代理**（``trust_env=False``）：部分开发机设置了 ``HTTP_PROXY``，
  走代理会把 ``127.0.0.1`` 请求转给代理并返回 502；云端请求则沿用它访问外网。
- **优雅降级**：模型不可用时抛 ``LLMUnavailable`` / ``LLMError``，由调用方决定
  退回结构化答案或纯关键词检索，不在本层静默编造。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from typing import Any, Iterator
from urllib.parse import urlparse

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_CHAT_MODEL = "qwen2.5:7b"
DEFAULT_EMBED_MODEL = "bge-m3"
# 单个分块（约 300 字）的向量化通常 <1s；整批首次建索引可能数十秒。
DEFAULT_CHAT_TIMEOUT = 180.0
DEFAULT_EMBED_TIMEOUT = 120.0
DEFAULT_HEALTH_TIMEOUT = 2.0

# 云端预设。端点均为 OpenAI 兼容协议，密钥按顺序取环境变量。
PROVIDERS: dict[str, dict[str, Any]] = {
    "ollama": {
        "label": "本机 Ollama",
        "kind": "ollama",
        "base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_CHAT_MODEL,
        "key_envs": (),
    },
    "deepseek": {
        "label": "DeepSeek",
        "kind": "openai",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "key_envs": ("CITY_LLM_API_KEY", "DEEPSEEK_API_KEY"),
    },
    "dashscope": {
        "label": "通义千问（DashScope）",
        "kind": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "key_envs": ("CITY_LLM_API_KEY", "DASHSCOPE_API_KEY"),
    },
    # 独立推理服务（vLLM / SGLang / TGI 等 OpenAI 兼容端点，支持连续批处理）。
    # 无 GPU 时默认不启用；在 compose 里用 profile=gpu 起 inference 服务，或指向自建端点。
    "vllm": {
        "label": "独立推理服务（vLLM / OpenAI 兼容）",
        "kind": "openai",
        "base_url": "http://inference:8000/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "key_envs": ("CITY_LLM_API_KEY", "VLLM_API_KEY"),
    },
}
PROVIDER_ALIASES = {
    "tongyi": "dashscope",
    "aliyun": "dashscope",
    "qwen-cloud": "dashscope",
    "inference": "vllm",
    "local-vllm": "vllm",
}


class LLMError(RuntimeError):
    """模型调用失败（HTTP 非 2xx、响应结构异常、JSON 不合法等）。"""


class LLMUnavailable(LLMError):
    """模型服务不可用（未启动、连接失败、超时）。"""


def _truthy(raw: str) -> bool:
    return str(raw or "").strip().lower() not in {"0", "false", "no", "off"}


def is_local_url(base_url: str) -> bool:
    """判断端点是否指向本机（loopback）。"""
    host = (urlparse(str(base_url or "")).hostname or "").lower()
    return host in {"localhost", "::1"} or host.startswith("127.")


def openai_base_url(base_url: str) -> str:
    """给本机 Ollama 补 ``/v1``；云端端点保持原样（DeepSeek 根路径也接受）。"""
    base = str(base_url or "").rstrip("/")
    if base.endswith("/v1"):
        return base
    return f"{base}/v1" if is_local_url(base) else base


def _resolve_provider(raw: str) -> str:
    key = str(raw or "ollama").strip().lower()
    key = PROVIDER_ALIASES.get(key, key)
    return key if key in PROVIDERS else "ollama"


def _api_key(preset: dict[str, Any]) -> tuple[str, str]:
    for name in preset["key_envs"]:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    return "", ""


def config() -> dict[str, Any]:
    """读取运行配置。只读环境变量，便于测试用 ``mock.patch.dict`` 覆盖。"""
    provider = _resolve_provider(os.environ.get("CITY_LLM_PROVIDER", "ollama"))
    preset = PROVIDERS[provider]
    base_url = os.environ.get("CITY_LLM_BASE_URL", "").strip() or preset["base_url"]
    chat_model = os.environ.get("CITY_LLM_MODEL", "").strip() or preset["model"]
    api_key, key_source = ("", "")
    if preset["kind"] != "ollama":
        api_key, key_source = _api_key(preset)
        # 自建 vLLM 常不启用鉴权：无密钥时填占位值，避免被云端校验逻辑拒掉
        if provider == "vllm" and not api_key:
            api_key, key_source = "vllm-no-key", ""
    fallback_setting = _truthy(os.environ.get("CITY_LLM_FALLBACK", "1"))
    fallback_base_url = (os.environ.get("CITY_LLM_FALLBACK_BASE_URL", "").strip()
                         or DEFAULT_BASE_URL).rstrip("/")
    fallback_model = (os.environ.get("CITY_LLM_FALLBACK_MODEL", "").strip()
                      or DEFAULT_CHAT_MODEL)
    local_base_url = base_url if provider == "ollama" else fallback_base_url
    return {
        "enabled": _truthy(os.environ.get("CITY_LLM_ENABLED", "1")),
        "provider": provider,
        "provider_label": preset["label"],
        "kind": preset["kind"],
        "base_url": base_url.rstrip("/"),
        "chat_model": chat_model,
        "api_key": api_key,
        "key_source": key_source,
        "embed_model": os.environ.get("CITY_EMBED_MODEL", DEFAULT_EMBED_MODEL),
        "chat_timeout": float(os.environ.get("CITY_LLM_TIMEOUT", DEFAULT_CHAT_TIMEOUT)),
        "embed_timeout": float(os.environ.get("CITY_EMBED_TIMEOUT", DEFAULT_EMBED_TIMEOUT)),
        # 云端才存在独立回退；本机 provider 的回退就是它自己，重试没有意义
        "fallback_setting": fallback_setting,
        "fallback_enabled": provider != "ollama" and fallback_setting,
        "fallback_base_url": fallback_base_url,
        "fallback_model": fallback_model,
        # 本机模型服务地址：provider=ollama 时即主端点，云端时是回退/向量端点
        "local_base_url": local_base_url.rstrip("/"),
        "local_only": is_local_url(base_url),
    }


def _client(base_url: str, timeout: float) -> httpx.Client:
    """本机端点绕过系统代理；云端沿用环境代理（外网通常需要）。"""
    local = is_local_url(base_url)
    return httpx.Client(
        base_url=base_url,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0 if local else 10.0)),
        trust_env=not local,  # 关键：避免 HTTP_PROXY 把 127.0.0.1 请求转给代理并返回 502
    )


def _wrap_request_error(exc: Exception, base_url: str) -> LLMUnavailable:
    base = str(base_url or "").rstrip("/")
    if base in {DEFAULT_BASE_URL, "http://localhost:11434"}:
        hint = "本地模型服务不可用（请先运行 `ollama serve`）"
    elif is_local_url(base):
        hint = f"模型服务不可用（{base}）"
    else:
        hint = "云端模型服务不可用（请检查网络、端点与 API Key）"
    return LLMUnavailable(f"{hint}：{type(exc).__name__}: {exc}")


# 多人在线：云端调用偶发 429/5xx/网络抖动时自动重试，避免一次抖动直接变成用户可见失败。
# 只重试瞬时错误；400/401/403 属于配置/请求问题，重试只会放大费用与延迟。
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF = 0.5
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def _max_retries() -> int:
    try:
        return max(0, min(6, int(os.environ.get("CITY_LLM_MAX_RETRIES", str(DEFAULT_MAX_RETRIES)))))
    except (TypeError, ValueError):
        return DEFAULT_MAX_RETRIES


def _retry_backoff(attempt: int) -> float:
    try:
        base = max(0.0, float(os.environ.get("CITY_LLM_RETRY_BACKOFF", str(DEFAULT_RETRY_BACKOFF))))
    except (TypeError, ValueError):
        base = DEFAULT_RETRY_BACKOFF
    return min(8.0, base * (2 ** attempt))


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[str, int], threading.BoundedSemaphore] = {}


def _slot(env_name: str):
    """按环境变量上限返回进程内推理并发信号量；0/未设置表示不限制。"""
    try:
        limit = max(0, int(os.environ.get(env_name, "0") or 0))
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return None
    key = (env_name, limit)
    with _INFLIGHT_LOCK:
        sem = _INFLIGHT.get(key)
        if sem is None:
            sem = threading.BoundedSemaphore(limit)
            _INFLIGHT[key] = sem
        return sem


def _post_json(
    base_url: str,
    path: str,
    payload: dict,
    timeout: float,
    api_key: str = "",
    *,
    kind: str = "chat",
) -> dict:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    sem = _slot("CITY_LLM_MAX_CONCURRENCY" if kind == "chat" else "CITY_EMBED_MAX_CONCURRENCY")
    attempts = _max_retries() + 1
    for attempt in range(attempts):
        last_try = attempt + 1 >= attempts
        try:
            def _do_request():
                with _client(base_url, timeout) as client:
                    return client.post(path, json=payload, headers=headers)

            if sem is None:
                resp = _do_request()
            else:
                with sem:
                    resp = _do_request()
        except httpx.HTTPError as exc:
            transient = isinstance(exc, (httpx.TimeoutException, httpx.TransportError))
            if not transient or last_try:
                raise _wrap_request_error(exc, base_url) from exc
            time.sleep(_retry_backoff(attempt))
            continue
        if resp.status_code >= 400:
            if resp.status_code in RETRYABLE_STATUS and not last_try:
                time.sleep(_retry_backoff(attempt))
                continue
            hint = ""
            if resp.status_code in {401, 403}:
                hint = "（密钥无效或无权限，请检查 CITY_LLM_API_KEY / 对应厂商密钥）"
            raise LLMError(f"模型接口 {path} 返回 {resp.status_code}{hint}: {resp.text[:200]}")
        try:
            return resp.json()
        except json.JSONDecodeError as exc:  # pragma: no cover - 模型服务异常
            raise LLMError(f"模型接口 {path} 返回非 JSON 响应") from exc
    # 循环必定在最后一次尝试中 raise 或 return；仅作类型收口。
    raise LLMUnavailable("模型接口重试后仍不可用")


def _list_models_at(base_url: str, timeout: float) -> list[dict]:
    try:
        with _client(base_url, timeout) as client:
            resp = client.get("/api/tags")
    except httpx.HTTPError as exc:
        raise _wrap_request_error(exc, base_url) from exc
    if resp.status_code >= 400:
        raise LLMError(f"模型列表接口返回 {resp.status_code}")
    return list((resp.json() or {}).get("models") or [])


def list_models(timeout: float = DEFAULT_HEALTH_TIMEOUT) -> list[dict]:
    """列出本机模型（含 capabilities）。失败时抛 ``LLMUnavailable``。

    始终探测 ``local_base_url``：云端 provider 下它指向回退/向量用的本机 Ollama。
    """
    return _list_models_at(config()["local_base_url"], timeout)


def _model_ready(models: list[dict], name: str) -> bool:
    """按名称匹配模型（容忍 ``qwen2.5`` 与 ``qwen2.5:7b`` 的简写）。"""
    target = (name or "").strip()
    if not target:
        return False
    for item in models:
        model_name = str(item.get("name") or "")
        if model_name == target:
            return True
        if ":" not in target and model_name.split(":")[0] == target:
            return True
    return False


def health(timeout: float = DEFAULT_HEALTH_TIMEOUT) -> dict[str, Any]:
    """探测模型配置与就绪状态（永不抛异常）。

    云端 provider **不主动请求云端**（避免状态轮询产生外网调用与费用），
    ``chat_ready`` 只表示密钥已配置；本机模型仍会探测，用于回退与向量检索。
    """
    cfg = config()
    result: dict[str, Any] = {
        "enabled": cfg["enabled"],
        "provider": cfg["provider"],
        "provider_label": cfg["provider_label"],
        "base_url": cfg["base_url"],
        "chat_model": cfg["chat_model"],
        "embed_model": cfg["embed_model"],
        "fallback_enabled": cfg["fallback_enabled"],
        "fallback_model": cfg["fallback_model"] if cfg["fallback_enabled"] else "",
        "local_only": cfg["local_only"],
        "available": False,
        "chat_ready": False,
        "embed_ready": False,
        "fallback_ready": False,
        "models": [],
        "error": "",
    }
    if not cfg["enabled"]:
        result["error"] = "已通过 CITY_LLM_ENABLED 关闭"
        return result

    models: list[dict] = []
    probe_error = ""
    try:
        models = list_models(timeout=timeout)
    except LLMError as exc:
        probe_error = str(exc)
    result["models"] = [
        {"name": m.get("name", ""), "capabilities": m.get("capabilities", [])}
        for m in models
    ]
    result["embed_ready"] = _model_ready(models, cfg["embed_model"])

    if cfg["provider"] == "ollama":
        result["available"] = not probe_error
        result["chat_ready"] = _model_ready(models, cfg["chat_model"])
        result["fallback_ready"] = result["chat_ready"]
        if probe_error:
            result["error"] = probe_error
        elif not result["chat_ready"]:
            result["error"] = (f"未找到对话模型 {cfg['chat_model']}"
                               f"（可运行 `ollama pull {cfg['chat_model']}`）")
        elif not result["embed_ready"]:
            result["error"] = (f"未找到向量模型 {cfg['embed_model']}"
                               f"（可运行 `ollama pull {cfg['embed_model']}`）")
        return result

    result["chat_ready"] = bool(cfg["api_key"])
    result["fallback_ready"] = _model_ready(models, cfg["fallback_model"])
    result["available"] = result["chat_ready"] or result["fallback_ready"]
    if not result["chat_ready"]:
        key_hint = " / ".join(PROVIDERS[cfg["provider"]]["key_envs"])
        result["error"] = f"未配置云端 API Key（{key_hint}）"
        if result["fallback_ready"]:
            result["error"] += f"，将回退本机 {cfg['fallback_model']}"
    elif not result["embed_ready"] and probe_error:
        # 对话可用但向量检索会退化——不是错误，给前端一个明确提示
        result["error"] = f"本机向量模型不可用，检索将退化为关键词：{probe_error}"
    return result


def _record(meta_out: dict | None, **fields: Any) -> None:
    if meta_out is not None:
        meta_out.update(fields)


# --------------------------------------------------------------------------- #
# 对话
# --------------------------------------------------------------------------- #
def _ollama_chat(
    messages: list[dict],
    model: str,
    temperature: float,
    num_ctx: int,
    timeout: float,
    base_url: str,
    json_mode: bool = False,
) -> str:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    if json_mode:
        payload["format"] = "json"
    data = _post_json(base_url, "/api/chat", payload, timeout)
    content = ((data.get("message") or {}).get("content") or "").strip()
    if not content:
        raise LLMError("模型返回空回答")
    return content


def _cloud_chat(
    messages: list[dict],
    model: str,
    temperature: float,
    timeout: float,
    base_url: str,
    api_key: str,
    json_mode: bool = False,
) -> str:
    if not api_key:
        raise LLMError("未配置云端 API Key")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        data = _post_json(base_url, "/chat/completions", payload, timeout, api_key)
    except LLMError as exc:
        # 个别兼容端点不认 response_format：去掉后重试一次（提示词里仍要求 JSON）
        if json_mode and "返回 400" in str(exc):
            payload.pop("response_format", None)
            data = _post_json(base_url, "/chat/completions", payload, timeout, api_key)
        else:
            raise
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("云端模型返回结构异常") from exc
    content = str(content or "").strip()
    if not content:
        raise LLMError("模型返回空回答")
    return content


def _chat_result(
    messages: list[dict],
    cfg: dict[str, Any],
    model: str | None,
    temperature: float,
    num_ctx: int,
    timeout: float | None,
    json_mode: bool,
    meta_out: dict | None,
) -> Any:
    """按 provider 调一次，云端失败回退本机。返回文本或已解析的 JSON。"""
    primary_model = model or cfg["chat_model"]
    timeout = timeout or cfg["chat_timeout"]

    def run_primary() -> str:
        if cfg["kind"] == "ollama":
            return _ollama_chat(messages, model=primary_model, temperature=temperature,
                                num_ctx=num_ctx, timeout=timeout,
                                base_url=cfg["base_url"], json_mode=json_mode)
        return _cloud_chat(messages, model=primary_model, temperature=temperature,
                           timeout=timeout, base_url=cfg["base_url"],
                           api_key=cfg["api_key"], json_mode=json_mode)

    def parse(raw: str) -> Any:
        return _extract_json(raw) if json_mode else raw

    if cfg["kind"] == "ollama":
        _record(meta_out, provider=cfg["provider"], model=primary_model,
                primary_model=primary_model, fallback=False, fallback_reason="")
        return parse(run_primary())

    try:
        result = parse(run_primary())
    except (LLMError, ValueError) as exc:
        if not cfg["fallback_enabled"]:
            if isinstance(exc, ValueError):
                raise LLMError(f"模型返回不是合法 JSON：{exc}") from exc
            raise
        _record(meta_out, provider=cfg["provider"], model=primary_model,
                primary_model=primary_model, fallback=False, fallback_reason="")
        try:
            raw = _ollama_chat(messages, model=cfg["fallback_model"],
                               temperature=temperature, num_ctx=num_ctx,
                               timeout=timeout, base_url=cfg["fallback_base_url"],
                               json_mode=json_mode)
            result = parse(raw)
        except (LLMError, ValueError) as fallback_exc:
            raise LLMUnavailable(
                f"云端模型失败（{exc}），本机回退也失败（{fallback_exc}）"
            ) from fallback_exc
        _record(meta_out, provider="ollama", model=cfg["fallback_model"],
                primary_model=primary_model, fallback=True, fallback_reason=str(exc)[:300])
        return result

    _record(meta_out, provider=cfg["provider"], model=primary_model,
            primary_model=primary_model, fallback=False, fallback_reason="")
    return result


def chat(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.2,
    num_ctx: int = 8192,
    timeout: float | None = None,
    meta_out: dict | None = None,
) -> str:
    """一次性对话（非流式），返回回答文本；云端失败自动回退本机。

    ``meta_out`` 非空时写入实际使用的 ``provider/model/fallback/fallback_reason``，
    供调用方写进结果与审计（回退不是静默行为）。
    """
    cfg = config()
    if not cfg["enabled"]:
        raise LLMUnavailable("模型能力已关闭（CITY_LLM_ENABLED=0）")
    return _chat_result(messages, cfg, model, temperature, num_ctx, timeout,
                        json_mode=False, meta_out=meta_out)


def _ollama_chat_stream(
    messages: list[dict],
    model: str,
    temperature: float,
    num_ctx: int,
    timeout: float,
    base_url: str,
) -> Iterator[str]:
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    sem = _slot("CITY_LLM_MAX_CONCURRENCY")
    guard = sem if sem is not None else contextlib.nullcontext()
    try:
        with guard:
            with _client(base_url, timeout) as client:
                with client.stream("POST", "/api/chat", json=payload) as resp:
                    if resp.status_code >= 400:
                        raise LLMError(f"模型接口 /api/chat 返回 {resp.status_code}")
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("error"):
                            raise LLMError(str(obj["error"])[:200])
                        delta = ((obj.get("message") or {}).get("content") or "")
                        if delta:
                            yield delta
                        if obj.get("done"):
                            break
    except httpx.HTTPError as exc:
        raise _wrap_request_error(exc, base_url) from exc


def _cloud_chat_stream(
    messages: list[dict],
    model: str,
    temperature: float,
    timeout: float,
    base_url: str,
    api_key: str,
) -> Iterator[str]:
    if not api_key:
        raise LLMError("未配置云端 API Key")
    payload = {"model": model, "messages": messages, "temperature": temperature, "stream": True}
    headers = {"Authorization": f"Bearer {api_key}"}
    sem = _slot("CITY_LLM_MAX_CONCURRENCY")
    guard = sem if sem is not None else contextlib.nullcontext()
    try:
        with guard:
            with _client(base_url, timeout) as client:
                with client.stream("POST", "/chat/completions", json=payload,
                                   headers=headers) as resp:
                    if resp.status_code >= 400:
                        raise LLMError(
                            f"模型接口 /chat/completions 返回 {resp.status_code}: "
                            f"{resp.read()[:200]!r}")
                    for line in resp.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        try:
                            obj = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("error"):
                            raise LLMError(str(obj["error"])[:200])
                        choices = obj.get("choices") or [{}]
                        delta = ((choices[0].get("delta") or {}).get("content") or "")
                        if delta:
                            yield delta
    except httpx.HTTPError as exc:
        raise _wrap_request_error(exc, base_url) from exc


def chat_stream(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.2,
    num_ctx: int = 8192,
    timeout: float | None = None,
    meta_out: dict | None = None,
) -> Iterator[str]:
    """流式对话，逐段 yield 文本增量；云端在**首个 token 之前**失败时回退本机。

    已经吐出部分内容后再失败不能悄悄换模型继续（用户会看到两段拼接的答案），
    此时抛 ``LLMError``，由调用方按降级处理。
    """
    cfg = config()
    if not cfg["enabled"]:
        raise LLMUnavailable("模型能力已关闭（CITY_LLM_ENABLED=0）")
    primary_model = model or cfg["chat_model"]
    timeout = timeout or cfg["chat_timeout"]
    _record(meta_out, provider=cfg["provider"], model=primary_model,
            primary_model=primary_model, fallback=False, fallback_reason="")

    if cfg["kind"] == "ollama":
        yield from _ollama_chat_stream(messages, primary_model, temperature, num_ctx,
                                       timeout, cfg["base_url"])
        return

    emitted = False
    fallback_reason = ""
    try:
        for delta in _cloud_chat_stream(messages, primary_model, temperature, timeout,
                                        cfg["base_url"], cfg["api_key"]):
            emitted = True
            yield delta
        return
    except LLMError as exc:
        if emitted:
            raise LLMError(f"云端流式中断（已输出部分内容）：{exc}") from exc
        if not cfg["fallback_enabled"]:
            raise
        fallback_reason = str(exc)[:300]

    try:
        for delta in _ollama_chat_stream(messages, cfg["fallback_model"], temperature,
                                         num_ctx, timeout, cfg["fallback_base_url"]):
            yield delta
    except LLMError as fallback_exc:
        raise LLMUnavailable(
            f"云端模型失败（{fallback_reason}），本机回退也失败：{fallback_exc}"
        ) from fallback_exc
    _record(meta_out, provider="ollama", model=cfg["fallback_model"],
            primary_model=primary_model, fallback=True, fallback_reason=fallback_reason)


# --------------------------------------------------------------------------- #
# JSON 输出
# --------------------------------------------------------------------------- #
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


def _extract_json(text: str) -> Any:
    """从模型输出里取第一个合法 JSON 值（容忍代码块、前后解释文字）。"""
    raw = str(text or "").strip().lstrip("\ufeff")
    if not raw:
        raise ValueError("模型返回空 JSON")
    fenced = _FENCE_RE.search(raw)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(raw[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("模型返回不是合法 JSON")


def _ensure_json_prompt(messages: list[dict]) -> list[dict]:
    """部分云端端点要求消息里出现 ``json`` 字样，否则拒绝 JSON 模式。"""
    if any("json" in str(item.get("content") or "").lower() for item in messages):
        return messages
    return [{"role": "system", "content": "只输出一个 JSON 对象，不要输出 Markdown 代码块或任何解释。"},
            *messages]


def chat_json(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.1,
    timeout: float | None = None,
    meta_out: dict | None = None,
) -> Any:
    """要求模型输出 JSON 并解析为对象；不合法视为失败并回退本机。

    返回 ``dict`` / ``list``（取决于模型输出）。解析失败抛 ``LLMError``，
    不会把半截 JSON 字符串悄悄交给调用方。
    """
    cfg = config()
    if not cfg["enabled"]:
        raise LLMUnavailable("模型能力已关闭（CITY_LLM_ENABLED=0）")
    prepared = _ensure_json_prompt(list(messages))
    return _chat_result(prepared, cfg, model, temperature, 8192, timeout,
                        json_mode=True, meta_out=meta_out)


# --------------------------------------------------------------------------- #
# 向量（始终本机）
# --------------------------------------------------------------------------- #
def embed(texts: list[str], model: str | None = None, timeout: float | None = None) -> list[list[float]]:
    """文本向量化（批量，始终走本机 Ollama）。空输入返回空列表。"""
    cfg = config()
    if not texts:
        return []
    if not cfg["enabled"]:
        raise LLMUnavailable("模型能力已关闭（CITY_LLM_ENABLED=0）")
    payload = {"model": model or cfg["embed_model"], "input": texts}
    data = _post_json(cfg["local_base_url"], "/api/embed", payload,
                      timeout or cfg["embed_timeout"], kind="embed")
    vectors = data.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise LLMError("向量接口返回结构异常")
    return [[float(x) for x in vec] for vec in vectors]

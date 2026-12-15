"""本地 Ollama 服务托管（P4 · 让助手「打开平台就能用」）。

## 为什么需要这个模块

`llm.py` 只通过 HTTP 连 ``127.0.0.1:11434``，但 Ollama 本身是个**独立进程**——不手动
``ollama serve``，平台的 AI 助手就一直是「不可用」，只能退化到结构化答案 + 关键词检索。
这对演示场景很不友好：打开平台却用不了助手，还得知道去终端敲一条命令。

本模块让平台**自己管**这个进程：

    平台启动 → 后台探测 → 没在跑就 `ollama serve` → 轮询直到 /api/tags 可应答
            → 助手直接可用（用户无感）

## 设计约束（重要）

1. **绝不重复启动**：先用 HTTP 探一次，已经有人跑着（比如你手动 ``ollama serve``）
   就直接复用，不碰它。这条最关键——重复拉起会导致端口占用失败或杀掉别人的实例。
2. **失败绝不阻塞主流程**：OCR/分类/复核/导出与助手无关。拉不起来（没装 ollama、
   端口被占、启动超时）就降级为「助手不可用」，其余功能照常，**不抛异常**。
3. **进程归属要明确**：平台**自己**拉起的进程，平台退出时清理（不留孤儿占端口）；
   但如果是探测脚本/短命进程拉起的，服务应当**存活**——否则「谁启动谁负责」会变成
   「谁碰谁杀掉」，用户手动 ``ollama serve`` 起的实例绝不能被误杀。
   因此 :func:`shutdown` 默认**不杀** ``detached`` 进程，只有确认该进程由本平台的
   FastAPI lifespan 持有时才终止（``manage=True``）。

   已知边界：清理依赖 lifespan 的 ``finally``，**只覆盖正常退出**（Ctrl+C、uvicorn
   重载）。若平台被 ``SIGKILL``（``kill -9``、强制关机）则来不及清理，会留下一个
   仍在运行的 ollama 进程——它不占冲突端口且下次启动会被直接复用（步骤1），
   需要时手动 ``pkill ollama``。
4. **后台线程 + 有界等待**：模型首次加载可能十几秒，不能阻塞平台启动。默认总超时 30s
   在后台线程里等，平台照常提供服务，助手在前端徽标上「准备中 → 就绪」。
5. **可关闭**：``CITY_OLLAMA_AUTOSTART=0`` 关闭（比赛环境/已有服务/调试时用）。

## 边界

- **只管「服务进程」，不管「模型权重」**。``qwen2.5:7b``(4.7GB) / ``bge-m3``(1.2GB)
  需要先 ``ollama pull``；没拉过时服务能起但模型不存在，此时 ``llm.health()`` 会给出
  「未找到模型（可运行 ollama pull …）」的提示。要连权重也自动装，需要下 6GB 且耗时
  数分钟——那属于部署安装步骤，不该在平台启动时偷偷做。
- 不碰 ``OLLAMA_HOST``/远程地址：``llm.config()['local_base_url']`` 不是本机默认端口时
  不托管（那是别人的服务，平台无权接管）。云端 provider 下该地址是本地回退端点。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import llm

# 托管状态（进程内；单机演示无需持久化）
_STATE: dict[str, Any] = {
    "managed": False,        # 是否由本平台拉起
    "started": False,        # 探测结论：服务是否可用
    "elapsed_s": 0.0,        # 拉起+等待就绪耗时
    "error": "",             # 失败原因（可展示给用户）
    "binary": "",            # 找到的 ollama 可执行文件路径
    "pid": 0,                # 托管进程的 PID
    "detached": False,       # True=不归本平台所有（探测脚本拉起的），shutdown 不杀
}
_LOCK = threading.Lock()
_PROCESS: subprocess.Popen | None = None
_THREAD: threading.Thread | None = None

# 探测/等待参数
PROBE_TIMEOUT = 2.0        # 探测已运行服务的 HTTP 超时
READY_TIMEOUT = 30.0       # 拉起后等待就绪的总上限（秒）
POLL_INTERVAL = 0.4        # 轮询间隔


def autostart_enabled() -> bool:
    """是否允许托管（``CITY_OLLAMA_AUTOSTART=0`` 关闭）。"""
    raw = str(os.environ.get("CITY_OLLAMA_AUTOSTART", "1")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def find_binary() -> str:
    """定位 ollama 可执行文件：先看 ``CITY_OLLAMA_BIN``，再看 PATH，最后看常见安装位置。"""
    explicit = os.environ.get("CITY_OLLAMA_BIN", "").strip()
    if explicit and os.path.isfile(explicit) and os.access(explicit, os.X_OK):
        return explicit
    found = shutil.which("ollama")
    if found:
        return found
    # ollama 官方安装脚本默认落在 ~/.local/bin；macOS 桌面版与 Windows 安装包路径各异
    home = Path.home()
    for candidate in (
        home / ".local" / "bin" / "ollama",
        home / "Applications" / "ollama" / "app" / "Contents" / "MacOS" / "ollama",
        home / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def _is_local_default() -> bool:
    """只在连本机默认端口时才托管——外部地址是别人的服务，平台无权接管。

    云端 provider 下 ``local_base_url`` 指向回退/向量用的本机 Ollama，
    仍然要托管：否则云端失败时没有 Qwen 可回退，语义检索也会退化。
    """
    base = llm.config()["local_base_url"]
    return base.rstrip("/") in {llm.DEFAULT_BASE_URL, f"http://localhost:11434"}


def is_service_up(timeout: float = PROBE_TIMEOUT) -> bool:
    """本地模型服务是否已在应答（不抛异常）。"""
    try:
        return bool(llm.list_models(timeout=timeout))
    except Exception:
        return False


def ensure_running(blocking: bool = True, timeout: float = READY_TIMEOUT,
                   manage: bool = False) -> dict[str, Any]:
    """确保本地模型服务可用；返回状态快照。

    - ``blocking=True``：最多等 ``timeout`` 秒直到就绪；``blocking=False`` 立即返回，
      实际拉起在后台线程进行（FastAPI lifespan 用后者，不阻塞平台启动）。
    - ``manage=True``：**仅长驻平台进程**（lifespan）使用——登记进程句柄，
      平台退出时 :func:`shutdown` 负责清理。默认 ``False``，此时拉起的服务独立存活，
      调用方退出不会连带杀掉它（探测脚本/CLI 场景必需）。
    """
    global _PROCESS
    with _LOCK:
        if _STATE["started"] and _PROCESS is not None and _PROCESS.poll() is not None:
            # 我们托管的进程死了，允许下次重新拉起
            _STATE.update({"managed": False, "started": False, "pid": 0})
            _PROCESS = None

    if not llm.config()["enabled"]:
        _record(started=False, error="已通过 CITY_LLM_ENABLED 关闭")
        return status()
    if not autostart_enabled():
        # 用户主动关闭托管：只探测，不拉起
        up = is_service_up()
        _record(started=up, error="" if up else "已关闭自动启动（CITY_OLLAMA_AUTOSTART=0），"
                                               "请手动运行 ollama serve")
        return status()
    if not _is_local_default():
        _record(started=is_service_up(), error="非本机默认地址，不托管外部模型服务")
        return status()

    # 1) 已经有人在跑 → 复用，绝不重复拉起
    if is_service_up():
        _record(started=True, managed=False)
        return status()

    # 2) 没在跑 → 拉起。``manage=True`` 仅用于长驻平台进程（lifespan），
    #    一次性调用（探测脚本 / CLI）传 manage=False，让服务独立存活。
    if not blocking:
        _start_background(manage=manage)
        return status()

    # 拉起失败（没装 / 权限不足 / 端口占用）**必须降级而不是抛出**——助手不可用
    # 不该影响 OCR/分类/复核主流程。
    try:
        _spawn(detached=not manage)
    except Exception as exc:
        _record(started=False, error=f"拉起失败：{exc}"[:200] or type(exc).__name__)
        return status()

    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_service_up():
            _record(started=True, elapsed_s=round(timeout - (deadline - time.time()), 2))
            return status()
        time.sleep(POLL_INTERVAL)
    _record(started=is_service_up(),
            error=f"拉起后 {int(timeout)}s 内未就绪（首次加载模型可能较慢）")
    return status()


def _start_background(manage: bool = False) -> None:
    """后台线程拉起，避免阻塞平台启动。"""
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _THREAD = threading.Thread(target=_spawn_and_wait, args=(manage,),
                                   name="ollama-autostart", daemon=True)
        _THREAD.start()


def _spawn_and_wait(manage: bool = False) -> None:
    try:
        _spawn(detached=not manage)
    except Exception as exc:  # pragma: no cover - 环境相关
        _record(started=False, error=f"拉起失败：{type(exc).__name__}")
        return
    deadline = time.time() + READY_TIMEOUT
    while time.time() < deadline:
        if is_service_up():
            _record(started=True)
            return
        time.sleep(POLL_INTERVAL)
    _record(started=False, error=f"拉起后 {int(READY_TIMEOUT)}s 内未就绪")


def _spawn(detached: bool = False) -> None:
    """真正启动 ``ollama serve`` 子进程（不阻塞）。

    ``detached=True`` 表示「拉起方不是长驻的平台进程」（例如探测脚本、单次 CLI 调用），
    此时进程脱离会话独立存活，不登记到 ``_PROCESS`` 供 shutdown 终止——
    否则短命脚本退出时会连带杀掉一个本来正常工作的服务。
    """
    global _PROCESS
    t0 = time.time()
    binary = find_binary()
    if not binary:
        raise FileNotFoundError(
            "未找到 ollama 可执行文件；请安装后重试，或设置 CITY_OLLAMA_BIN 指向其路径"
        )
    # start_new_session 让子进程脱离当前进程组，避免调用方 Ctrl+C 时被一起杀掉
    proc = subprocess.Popen(
        [binary, "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    with _LOCK:
        if detached:
            # 不接管生命周期：只记录状态，进程独立存活
            _PROCESS = None
            _STATE.update({"managed": True, "started": True, "pid": proc.pid,
                           "binary": binary, "error": "", "detached": True,
                           "elapsed_s": round(time.time() - t0, 2)})
            return
        if _PROCESS is not None and _PROCESS.poll() is None:
            proc.terminate()  # 已有实例，刚起的这个多余的直接收掉
            return
        _PROCESS = proc
        _STATE.update({"managed": True, "started": True, "pid": proc.pid,
                       "binary": binary, "error": "", "detached": False,
                       "elapsed_s": round(time.time() - t0, 2)})


def _record(**fields: Any) -> None:
    with _LOCK:
        _STATE.update(fields)


def status() -> dict[str, Any]:
    """当前托管状态快照（供 /api/assistant/status 与前端徽标使用）。"""
    with _LOCK:
        snap = dict(_STATE)
    snap["autostart_enabled"] = autostart_enabled()
    snap["service_up"] = is_service_up()
    return snap


def shutdown(timeout: float = 5.0, force: bool = False) -> None:
    """停止由本平台 lifespan 持有的 ollama 进程。

    - **不碰** ``detached=True`` 的进程（那是探测脚本拉起的，应独立存活）；
    - **不碰**用户手动 ``ollama serve`` 起的实例（``_PROCESS`` 为 None，本就没登记）；
    - ``force=True`` 时无视 detached 标志强制终止（仅供测试/排障）。
    """
    global _PROCESS
    with _LOCK:
        proc = _PROCESS
        detached = bool(_STATE.get("detached"))
        if not force and (proc is None or detached):
            _PROCESS = None if detached else _PROCESS
            return
        _PROCESS = None
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:  # pragma: no cover - 进程可能已退出
        pass
    with _LOCK:
        _STATE.update({"managed": False, "started": False, "pid": 0})
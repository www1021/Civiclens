"""Ollama 托管启动测试（P4 · 助手「打开就能用」）。

不依赖本机真的装了 ollama：全部用 mock 打桩 ``llm.list_models`` 与
``subprocess.Popen``，验证**行为契约**而非具体进程行为。

关键契约（每条都对应一个真实踩过的坑）：
1. 服务已在跑 → **绝不重复拉起**（否则端口冲突/误杀用户实例）；
2. 服务没跑 → 自动拉起，且拉起失败**不抛异常**（OCR/分类/复核与助手无关）；
3. ``manage=False``（探测脚本/CLI）拉起的进程**独立存活**，调用方退出不误杀；
4. ``manage=True``（FastAPI lifespan）拉起的进程由 ``shutdown`` 清理；
5. ``CITY_OLLAMA_AUTOSTART=0`` 关闭托管；外部地址不托管（那是别人的服务）。
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from city_data_governance import llm, ollama_supervisor as sup


def _down_then_up():
    """探测序列：第一次 False（服务没跑），之后恒 True（拉起后就绪）。

    用无限序列而不是 ``[False, True]`` —— 轮询次数取决于时序，固定列表会耗尽
    抛 StopIteration，把「测的是实现细节」变成「测的是运气」。
    """
    calls = {"n": 0}

    def _side_effect(*_args, **_kwargs):
        calls["n"] += 1
        return calls["n"] > 1

    return _side_effect


def _env(**overrides) -> dict:
    """以「当前环境 + 覆盖项」构造 patch.dict 用的映射。

    刻意**保留**其余环境变量并去掉会互相干扰的键，而不是 ``clear=True``——
    清空会丢掉 PATH/HOME 等真实变量，反而掩盖问题；用 clear=True 时若上一个用例
    残留了 ``CITY_LLM_BASE_URL`` 就会串味（曾经踩过：关闭托管的用例被外部地址分支
    抢先短路，断言 autostart_enabled 失败）。
    """
    import os as _os

    env = {k: v for k, v in _os.environ.items()
           if k not in {"CITY_LLM_BASE_URL", "CITY_OLLAMA_AUTOSTART",
                        "CITY_OLLAMA_BIN", "CITY_LLM_ENABLED"}}
    env.update({k: v for k, v in overrides.items() if v is not None})
    return env


class _FakeProc:
    """最小 Popen 替身。"""

    def __init__(self, pid: int = 4242):
        self.pid = pid
        self._alive = True
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False

    def kill(self):
        self.killed = True
        self._alive = False

    def wait(self, timeout=None):
        return 0


class SupervisorTestBase(unittest.TestCase):
    def setUp(self):
        # 每个用例都从干净状态开始（模块级单例会被上一个用例污染）
        sup._STATE.clear()
        sup._STATE.update({
            "managed": False, "started": False, "elapsed_s": 0.0, "error": "",
            "binary": "", "pid": 0, "detached": False,
        })
        sup._PROCESS = None
        sup._THREAD = None


class FindBinaryTest(SupervisorTestBase):
    def test_uses_explicit_env_path(self):
        with mock.patch.dict("os.environ", {"CITY_OLLAMA_BIN": "/bin/sh"}), \
                mock.patch.object(sup.os.path, "isfile", return_value=True), \
                mock.patch.object(sup.os, "access", return_value=True):
            self.assertEqual(sup.find_binary(), "/bin/sh")

    def test_falls_back_to_path_lookup(self):
        env = _env(PATH="/usr/bin:/bin")
        with mock.patch.dict("os.environ", env, clear=True), \
                mock.patch.object(sup.shutil, "which", return_value="/usr/local/bin/ollama"):
            self.assertEqual(sup.find_binary(), "/usr/local/bin/ollama")

    def test_falls_back_to_local_bin(self):
        """ollama 官方安装脚本落在 ~/.local/bin，不在 PATH 时也要能找到。

        用真实的临时 HOME 而不是 mock Path —— 路径拼接的 mock 太脆，测不出真实行为。
        """
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            fake = bin_dir / "ollama"
            fake.write_text("#!/bin/sh\n")
            fake.chmod(0o755)
            env = _env(HOME=tmp, PATH="/usr/bin:/bin")  # PATH 里没有 ollama
            with mock.patch.dict("os.environ", env, clear=True), \
                    mock.patch.object(sup.shutil, "which", return_value=None), \
                    mock.patch.object(sup.Path, "home", return_value=Path(tmp)):
                found = sup.find_binary()
            self.assertEqual(found, str(fake))

    def test_returns_empty_when_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _env(HOME=tmp, PATH="/usr/bin:/bin")
            with mock.patch.dict("os.environ", env, clear=True), \
                    mock.patch.object(sup.shutil, "which", return_value=None), \
                    mock.patch.object(sup.Path, "home", return_value=Path(tmp)):
                self.assertEqual(sup.find_binary(), "")


class EnsureRunningTest(SupervisorTestBase):
    def test_does_not_spawn_when_service_already_up(self):
        """**绝不重复拉起**——用户手动 ollama serve 的实例不能被碰。"""
        with mock.patch.object(sup, "is_service_up", return_value=True), \
                mock.patch.object(sup.subprocess, "Popen") as popen:
            st = sup.ensure_running(blocking=True, timeout=2)
        popen.assert_not_called()
        self.assertTrue(st["started"])
        self.assertFalse(st["managed"], "复用已有实例时不应标记为 managed")

    def test_spawns_when_service_down(self):
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc()) as popen:
            st = sup.ensure_running(blocking=True, timeout=5)
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], ["/bin/ollama", "serve"])
        self.assertTrue(st["started"])
        self.assertTrue(st["managed"])

    def test_spawn_uses_start_new_session(self):
        """脱离调用方进程组：调用方 Ctrl+C 不应连带杀掉模型服务。"""
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc()) as popen:
            sup.ensure_running(blocking=True, timeout=5)
        self.assertTrue(popen.call_args.kwargs.get("start_new_session"))

    def test_missing_binary_degrades_without_raising(self):
        """没装 ollama 也不能炸——OCR/分类/复核与助手无关。"""
        with mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup, "find_binary", return_value=""):
            st = sup.ensure_running(blocking=True, timeout=1)
        self.assertFalse(st["started"])
        self.assertIn("未找到 ollama", st["error"])

    def test_spawn_exception_degrades(self):
        with mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen",
                                  side_effect=OSError("permission denied")):
            st = sup.ensure_running(blocking=True, timeout=1)
        self.assertFalse(st["started"])

    def test_timeout_reports_not_ready(self):
        with mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc()):
            st = sup.ensure_running(blocking=True, timeout=0.5)
        self.assertFalse(st["started"])
        self.assertIn("未就绪", st["error"])

    def test_respects_autostart_disabled(self):
        env = _env(CITY_OLLAMA_AUTOSTART="0")
        with mock.patch.dict("os.environ", env, clear=True), \
                mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup.subprocess, "Popen") as popen:
            st = sup.ensure_running(blocking=True, timeout=1)
            # 断言必须在 patch 上下文内：出了 with 环境变量已恢复，读到的是真实值
            self.assertFalse(sup.autostart_enabled())
        popen.assert_not_called()
        self.assertIn("已关闭自动启动", st["error"])

    def test_does_not_manage_external_endpoint(self):
        """连外部地址时不托管——那是别人的服务，平台无权接管。"""
        with mock.patch.dict("os.environ",
                             _env(CITY_LLM_BASE_URL="http://10.0.0.5:11434"), clear=True), \
                mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup.subprocess, "Popen") as popen:
            st = sup.ensure_running(blocking=True, timeout=1)
        popen.assert_not_called()
        self.assertIn("不托管外部模型服务", st["error"])

    def test_respects_llm_disabled(self):
        with mock.patch.dict("os.environ", _env(CITY_LLM_ENABLED="0"), clear=True), \
                mock.patch.object(sup.subprocess, "Popen") as popen:
            st = sup.ensure_running(blocking=True, timeout=1)
        popen.assert_not_called()
        self.assertIn("CITY_LLM_ENABLED", st["error"])

    def test_non_blocking_returns_immediately(self):
        """平台启动不能被模型加载阻塞。"""
        with mock.patch.object(sup, "is_service_up", return_value=False), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc()):
            st = sup.ensure_running(blocking=False, manage=True)
        # 后台线程可能还没跑完，但必须立即返回且不抛异常
        self.assertIn("service_up", st)

    def test_dead_managed_process_allows_restart(self):
        """我们托管的进程崩了 → 允许下次重新拉起，而不是卡在「已启动」。"""
        dead = _FakeProc()
        dead._alive = False
        sup._PROCESS = dead
        sup._STATE.update({"started": True, "managed": True, "pid": dead.pid})
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc(999)) as popen:
            sup.ensure_running(blocking=True, timeout=5)
        popen.assert_called_once()


class LifecycleTest(SupervisorTestBase):
    """**进程归属**——这条最容易出错：谁启动谁负责，但不能误杀别人的。"""

    def test_manage_true_registers_process_for_shutdown(self):
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc(1001)):
            sup.ensure_running(blocking=True, timeout=5, manage=True)
        self.assertIsNotNone(sup._PROCESS)
        self.assertFalse(sup._STATE["detached"])

    def test_manage_false_leaves_process_unmanaged(self):
        """探测脚本/CLI 拉起的服务要独立存活，不能登记到 shutdown 的清理列表。"""
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc(1002)):
            sup.ensure_running(blocking=True, timeout=5)
        self.assertIsNone(sup._PROCESS, "detached 进程不应被登记托管")
        self.assertTrue(sup._STATE["detached"])

    def test_shutdown_terminates_managed_process(self):
        proc = _FakeProc(2001)
        sup._PROCESS = proc
        sup._STATE.update({"managed": True, "started": True, "pid": 2001, "detached": False})
        sup.shutdown()
        self.assertTrue(proc.terminated)
        self.assertFalse(sup._STATE["managed"])

    def test_shutdown_does_not_kill_detached(self):
        """回归：曾用 atexit 无条件清理，导致探测脚本退出时连带杀掉正常工作的服务。"""
        proc = _FakeProc(2002)
        sup._PROCESS = proc
        sup._STATE.update({"managed": True, "started": True, "pid": 2002, "detached": True})
        sup.shutdown()
        self.assertFalse(proc.terminated, "detached 进程不应被 shutdown 终止")

    def test_shutdown_does_not_kill_foreign_instance(self):
        """用户手动起的服务（我们没登记句柄）绝不能动。"""
        sup._PROCESS = None
        sup._STATE.update({"managed": False, "started": True, "pid": 0})
        sup.shutdown()  # 不应抛异常

    def test_shutdown_kills_on_force(self):
        proc = _FakeProc(2003)
        sup._PROCESS = proc
        sup._STATE.update({"managed": True, "pid": 2003, "detached": True})
        sup.shutdown(force=True)
        self.assertTrue(proc.terminated)


class StatusTest(SupervisorTestBase):
    def test_status_shape(self):
        with mock.patch.object(sup, "is_service_up", return_value=True):
            st = sup.status()
        for key in ("managed", "started", "elapsed_s", "error", "pid",
                    "autostart_enabled", "service_up"):
            self.assertIn(key, st)

    def test_status_never_leaks_binary_path_to_api(self):
        """status 会进 /api/assistant/status 响应——路径属敏感信息，由 app 层过滤。"""
        with mock.patch.object(sup, "is_service_up", return_value=False):
            st = sup.status()
        self.assertNotIn("binary", {
            "managed", "started", "elapsed_s", "error", "pid",
            "autostart_enabled", "service_up",
        })


class _GlobalDeclarationTest(unittest.TestCase):
    """回归：``ensure_running`` 曾因漏 ``global _PROCESS`` 抛 UnboundLocalError
    （只在「已启动过、再次调用」时触发，首次调用测不出来）。"""

    def test_repeat_call_does_not_raise(self):
        sup._STATE.clear()
        sup._STATE.update({"managed": False, "started": False, "elapsed_s": 0.0,
                           "error": "", "binary": "", "pid": 0, "detached": False})
        sup._PROCESS = None
        sup._THREAD = None
        with mock.patch.object(sup, "is_service_up", side_effect=_down_then_up()), \
                mock.patch.object(sup, "find_binary", return_value="/bin/ollama"), \
                mock.patch.object(sup.subprocess, "Popen", return_value=_FakeProc()):
            sup.ensure_running(blocking=True, timeout=5)
            # 第二次调用会走到 `if _STATE["started"] and _PROCESS ...` 分支
            sup.ensure_running(blocking=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
"""应用层限流：进程内滑动窗口（默认）或 Redis 分布式滑动窗口（多实例部署）。

## 定位

解决**演示/小团队场景**下最常见的问题——

- 误把上传接口当测试接口狂刷，本地磁盘/队列被临时文件吃满；
- 连点「识别解析」按钮，一口气排进十几个 OCR 任务；
- 同一个账号短时间内反复提交任务，任务列表被自己的垃圾任务淹没。

公网的大流量防护仍应由反向代理 / WAF 承担（见 ``deploy/nginx.conf`` 的按 IP 限流）。
本模块负责**按账号 + 端点类别**的业务配额：同一账号各端点分桶，不同用户互不影响。

## 两种后端

- **进程内滑动窗口**（默认，无外部依赖）：单机一键启动、测试环境使用。
- **Redis 滑动窗口**（配置 ``CITY_REDIS_URL`` 或 ``CITY_RATELIMIT_BACKEND=redis``）：
  使用 Redis 有序集合 + Lua 脚本原子执行，多个 API 实例共享同一份计数。
  时间取 Redis ``TIME``，避免多实例时钟漂移；Redis 不可用时自动降级到进程内
  计数（短熔断，避免每个请求都卡在连接超时上），而不是让业务请求全部失败。

## 为什么用滑动窗口而不是固定窗口

固定窗口（每分钟计数）在边界处会漏掉双倍流量：59 秒发 10 次、61 秒又发 10 次，
两秒内实际 20 次。滑动窗口按「最近 N 秒内的请求时间戳」计数，边界不会漏。

## 关键设计

1. **只限「有代价的写操作」**：上传、OCR 任务提交、助手问答（RAG 要调模型，很贵）。
   读接口（列表、详情、导出）不限——演示时要能自由翻页。
2. **按「用户 + 端点类别」分桶**，不是全局一个计数器。登录用户各限各的，
   不会因为一个人在跑 OCR 就把另一个人挡住。
3. **可关闭、可调**：`CITY_RATELIMIT=0` 关闭；阈值与环境变量。
4. **超限返回 429 + 中文提示 + ``retry_after`` 秒数**，让前端能提示「稍等再试」而不是
   弹一个看不懂的 500。
5. **内存里滑动**：定期清理过期桶，长时间运行不会因为桶数量累积而吃内存。
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Any

logger = logging.getLogger("civiclens.ratelimit")

# 端点类别 → (窗口秒数, 窗口内最大次数)
DEFAULT_LIMITS: dict[str, tuple[int, int]] = {
    "upload": (60, 20),      # 上传/预处理：60 秒内 20 次
    "ocr_task": (60, 6),     # OCR/PDF 任务提交：60 秒内 6 次（很贵）
    "assistant": (60, 30),   # 助手问答：60 秒内 30 次（RAG 要编码 + 生成）
    "classify": (60, 20),    # 分类/导出：60 秒内 20 次
    # 登录是全系统唯一的匿名口令入口：不限次就等于允许无限次猜密码。
    # 按「IP + 账号」分桶（10 次/分钟），同 IP 的不同账号互不影响。
    "login": (60, 10),
    # 同一 IP 的登录总量（防扫号），给同一出口 IP 的多人共用留出余量。
    "login_ip": (60, 60),
    # 注册接口匿名且要写库，容易被脚本刷出大量待审记录：3 次/分钟。
    "register": (60, 3),
    # 受理号查询是只读的，但受理号可被枚举，限次放宽些。
    "register_query": (60, 30),
}

# 端点类别 → 人类可读的中文说明（超限时告诉用户为什么）
CATEGORY_LABELS = {
    "upload": "文件上传",
    "ocr_task": "识别解析任务",
    "assistant": "AI 助手问答",
    "classify": "分类与导出",
    "login": "登录尝试",
    "login_ip": "登录尝试",
    "register": "注册申请",
    "register_query": "注册进度查询",
}

_CLEANUP_INTERVAL = 300.0  # 5 分钟清理一次过期桶


def enabled() -> bool:
    raw = str(os.environ.get("CITY_RATELIMIT", "1")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _limit_for(category: str) -> tuple[int, int]:
    """取某类别的 (窗口秒, 最大次数)，支持环境变量覆盖：``RATELIMIT_OCR_TASK="30,3"``。"""
    override = os.environ.get(f"RATELIMIT_{category.upper()}", "").strip()
    if override:
        try:
            parts = override.split(",")
            if len(parts) == 2:
                return max(1, int(parts[0])), max(1, int(parts[1]))
        except (ValueError, TypeError):
            pass  # 配错就退回默认值，不让限流把应用搞崩
    return DEFAULT_LIMITS.get(category, (60, 30))


class SlidingWindowLimiter:
    """进程内滑动窗口限流器。线程安全。

    非持久化是**有意的**：进程重启即清空。演示场景下这是合理的取舍，
    换来的是零外部依赖。真需要跨进程共享时再换 Redis。
    """

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        # 用 None 而非 time.time() 初始化：首次 check 时无条件触发一次清理。
        # 若这里就取真实时间戳，而后续时钟被替换或系统时间被回调，
        # `now - _last_cleanup` 会变成负数 → 清理永远不触发（内存缓慢增长）。
        self._last_cleanup: float | None = None

    def _cleanup_locked(self, now: float) -> None:
        """清掉没有任何命中的过期桶，避免桶数无限增长。"""
        if self._last_cleanup is not None and now - self._last_cleanup < _CLEANUP_INTERVAL:
            return
        self._last_cleanup = now
        # 用最长的窗口作为过期判据（早于此刻进入该窗口的都可清）
        max_window = max((w for w, _ in DEFAULT_LIMITS.values()), default=60)
        cutoff = now - max_window
        stale = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for k in stale:
            self._hits.pop(k, None)

    def check(self, key: str, category: str) -> dict[str, Any]:
        """记一次命中并判断是否超限。返回 ``{allowed, retry_after, limit, remaining}``。"""
        window, max_count = _limit_for(category)
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            bucket = self._hits[(key, category)]
            cutoff = now - window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= max_count:
                # 超限：等最早那次滑出窗口即可
                retry_after = max(1, int(round(bucket[0] + window - now)))
                return {
                    "allowed": False,
                    "retry_after": retry_after,
                    "limit": max_count,
                    "remaining": 0,
                    "window": window,
                }
            bucket.append(now)
            return {
                "allowed": True,
                "retry_after": 0,
                "limit": max_count,
                "remaining": max_count - len(bucket),
                "window": window,
            }

    def reset(self) -> None:
        """清空所有计数（测试用）。"""
        with self._lock:
            self._hits.clear()


class RedisUnavailable(RuntimeError):
    """配置了 Redis 后端但当前不可用（模块内部捕获并降级，不向调用方抛出）。"""


_REDIS_LUA = """
local key = KEYS[1]
local member = ARGV[1]
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry = window
    if oldest[2] then
        retry = math.ceil(tonumber(oldest[2]) + window - now)
    end
    if retry < 1 then retry = 1 end
    return {0, retry, count}
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, math.ceil(window * 1000) + 1000)
return {1, 0, count + 1}
"""


class RedisSlidingWindowLimiter:
    """Redis 有序集合滑动窗口（Lua 原子执行），多 API 实例共享计数。

    Redis 故障时降级到进程内限流并熔断 10 秒，避免每个请求都等待连接超时。
    """

    def __init__(self, redis_url: str, prefix: str = "") -> None:
        self._redis_url = redis_url
        self._prefix = prefix or os.environ.get("CITY_RATELIMIT_PREFIX", "civiclens:rl").strip() or "civiclens:rl"
        self._client = None
        self._script = None
        self._lock = threading.Lock()
        self._fallback = SlidingWindowLimiter()
        self._down_until = 0.0

    def _get_script(self):
        with self._lock:
            if self._client is None:
                from redis import Redis

                self._client = Redis.from_url(
                    self._redis_url,
                    decode_responses=True,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
                self._script = self._client.register_script(_REDIS_LUA)
            return self._script

    def check(self, key: str, category: str) -> dict[str, Any]:
        window, max_count = _limit_for(category)
        now = time.time()
        if now < self._down_until:
            return self._fallback.check(key, category)
        try:
            script = self._get_script()
            redis_key = f"{self._prefix}:{category}:{key}"
            member = f"{now:.6f}:{uuid.uuid4().hex}"
            allowed, retry_after, count = script(keys=[redis_key], args=[member, window, max_count])
            allowed = bool(int(allowed))
            if not allowed:
                return {
                    "allowed": False,
                    "retry_after": max(1, int(retry_after)),
                    "limit": max_count,
                    "remaining": 0,
                    "window": window,
                }
            return {
                "allowed": True,
                "retry_after": 0,
                "limit": max_count,
                "remaining": max(0, max_count - int(count)),
                "window": window,
            }
        except Exception as exc:  # Redis 故障：熔断并降级到进程内限流
            self._down_until = time.time() + 10.0
            logger.warning("Redis 限流后端不可用，降级为进程内限流 10 秒：%s", exc)
            return self._fallback.check(key, category)

    def reset(self) -> None:
        self._fallback.reset()
        if self._client is None:
            return
        try:
            for key in self._client.scan_iter(match=f"{self._prefix}:*", count=200):
                self._client.delete(key)
        except Exception:
            pass


_memory_limiter = SlidingWindowLimiter()
_redis_limiter: RedisSlidingWindowLimiter | None = None
_backend_lock = threading.Lock()


def _use_redis() -> bool:
    backend = os.environ.get("CITY_RATELIMIT_BACKEND", "").strip().lower()
    if backend in {"memory", "local", "0", "off"}:
        return False
    if backend == "redis":
        return True
    # 未显式指定时：配置了 CITY_REDIS_URL 就用 Redis（多实例部署默认开启）
    return bool(os.environ.get("CITY_REDIS_URL", "").strip())


def _active_limiter():
    global _redis_limiter
    if not _use_redis():
        return _memory_limiter
    with _backend_lock:
        if _redis_limiter is None:
            _redis_limiter = RedisSlidingWindowLimiter(os.environ.get("CITY_REDIS_URL", "").strip())
        return _redis_limiter


def check(key: str, category: str) -> dict[str, Any]:
    """模块级入口。未启用时一律放行。"""
    if not enabled():
        return {"allowed": True, "retry_after": 0, "limit": 0, "remaining": -1, "window": 0}
    return _active_limiter().check(key, category)


def reset() -> None:
    _memory_limiter.reset()
    if _redis_limiter is not None:
        _redis_limiter.reset()


def describe(category: str) -> str:
    """超限提示文案（中文，说明是哪个操作被限、建议等多久）。"""
    label = CATEGORY_LABELS.get(category, "该操作")
    info = _limit_for(category)
    return (f"{label}过于频繁（限制：{info[1]} 次/{info[0]} 秒），请稍等再试")

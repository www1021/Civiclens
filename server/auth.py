"""登录鉴权：用户管理、密码哈希、JWT 签发校验、FastAPI 依赖注入。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import jwt
from fastapi import Header, HTTPException, Query, Request

from . import audit
from .database import get_conn, get_meta, init_db, set_meta

ALGORITHM = "HS256"
TOKEN_TTL_HOURS = 8
ROLES = ("admin", "operator", "reviewer")
ROLE_LABELS = {"admin": "管理员", "operator": "业务人员", "reviewer": "复核员"}

# 「首次登录必须先改密」状态下仍可访问的端点。
# 用白名单而非给每个端点挂依赖：默认拒绝，漏一处也不会放行。
MUST_CHANGE_PASSWORD_ALLOWLIST = frozenset(
    {
        "/api/auth/me",
        "/api/auth/change-password",
        "/api/auth/logout",
    }
)

DEFAULT_USERS = (
    ("admin", "admin123", "admin"),
    ("operator", "operator123", "operator"),
    ("reviewer", "reviewer123", "reviewer"),
)

# ---------- 账号名 ----------
#
# 内网里用中文账号更贴近真实：管理员核对审批时看「张三」比看 zhangsan 快，
# 本人也不容易记错自己的账号。所以这里放行汉字，而不是要求拼音。
#
# 规则：2-32 位；首字符必须是汉字或英文字母（不能是数字/下划线，免得和工号混）；
# 中间可用汉字、字母、数字、下划线和姓名间隔符「·」（阿依古丽·买买提这类
# 姓名在政务场景真实存在）；结尾不能是「·」。
#
# 刻意不放行空格与其余标点：不是安全考虑（写入全部走参数化查询），而是为了
# 让「张 三」和「张三」不会变成两个看起来一模一样的账号。
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
USERNAME_RE = re.compile(
    rf"^[{_CJK}A-Za-z](?:[{_CJK}A-Za-z0-9_·]{{0,30}}[{_CJK}A-Za-z0-9_])$"
)
USERNAME_MAX = 32
USERNAME_HINT = "账号需 2-32 位，可用中文、字母、数字、下划线，并以中文或字母开头"


def normalize_username(username: str) -> str:
    """统一 Unicode 形式（NFC）并去掉首尾空白。

    只做 NFC、不做 NFKC：NFKC 会把全角字母折叠成半角（`Ａ` → `A`），等于悄悄
    改掉用户输入的账号；NFC 只合并「同一字符的组合写法」，不会改字面。
    不归一化就会出现「看着一样、登录却说不存在」这种最难查的问题。
    """
    return unicodedata.normalize("NFC", (username or "").strip())


def validate_username(username: str) -> str:
    """校验并返回规范化后的账号名。中文、字母均可，见 ``USERNAME_RE``。"""
    username = normalize_username(username)
    if not USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail=USERNAME_HINT)
    return username


# ---------- 登录主体：账号名 or 手机号 ----------

# 中国大陆手机号：1 开头、第二位 3-9、共 11 位。
# 账号名必须中文或字母开头，因此「11 位纯数字」只可能是手机号，不存在歧义。
LOGIN_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def _as_login_phone(identifier: str) -> str:
    """输入形如手机号则返回规范化号码，否则返回空串。

    顺手去掉空格与连字符：用户从名片、文档里复制号码时常带 ``138-0013-8000``。
    """
    value = (identifier or "").strip().replace(" ", "").replace("-", "")
    return value if LOGIN_PHONE_RE.match(value) else ""


def login_subject(identifier: str) -> str:
    """登录主体的脱敏标识，用于**审计事件**与**限流分桶**。

    手机号绝不能以明文进 ``auth_events`` 或内存限流键：审计表长期保留，
    手机号属于个人信息。用户名原样返回（它本来就是业务标识）。
    """
    phone = _as_login_phone(identifier)
    if phone:
        from .accounts import mask_phone  # 延迟导入，避免与 accounts 循环依赖

        return mask_phone(phone)
    return normalize_username(identifier)[:64]


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()


def hash_password(password: str, salt: str) -> str:
    """公开别名：``accounts.py`` 建号与改密复用同一套哈希参数。"""
    return _hash_password(password, salt)


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """常量时间比较，避免按字节提前返回泄露哈希前缀。"""
    return hmac.compare_digest(_hash_password(password, salt), expected_hash or "")


def _get_secret() -> str:
    secret = get_meta("jwt_secret")
    if not secret:
        secret = secrets.token_hex(32)
        set_meta("jwt_secret", secret)
    return secret


def init_users() -> None:
    """建表并写入内置默认账号（幂等）。"""
    init_db()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with get_conn() as conn:
        for username, password, role in DEFAULT_USERS:
            # 直接 INSERT OR IGNORE，不做「先查后插」：多实例同时启动时两个进程都可能
            # 查到不存在，并发插入会有一个撞唯一键导致启动失败（compose 双 API 实测过）。
            # SQLite 与 PostgreSQL 方言层都把它翻成 ON CONFLICT DO NOTHING，天然幂等。
            salt = secrets.token_hex(16)
            conn.execute(
                "INSERT OR IGNORE INTO users"
                " (username, password_hash, salt, role, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, _hash_password(password, salt), salt, role, now),
            )


def verify_login(identifier: str, password: str, ip: str = "") -> dict:
    """校验账号密码。账号位置**同时接受账号名与注册手机号**。

    为什么放开手机号：真实使用者记不住管理员分配的账号名（内网里尤甚），
    但一定记得自己的号码。账号名规则要求以中文或字母开头，所以「11 位
    纯数字」只可能是手机号，两种输入不存在歧义，不必让用户先选类型。

    手机号只以 HMAC 参与查询；审计里写的是掩码，明文手机号不落库。
    """
    phone = _as_login_phone(identifier)
    if phone:
        from .accounts import find_user_by_phone  # 延迟导入：accounts 反过来依赖本模块

        row = find_user_by_phone(phone)
    else:
        # 用户从别处复制的「张三」可能带组合字符，不归一化就会和库里的写法
        # 对不上，表现为「账号不存在」。
        username = normalize_username(identifier)
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if not row or not verify_password(password, row["salt"], row["password_hash"]):
        # 不区分「用户不存在」与「密码错」，避免账号枚举
        audit.log_event(
            "login_fail", username=login_subject(identifier), ip=ip, detail="bad_credentials"
        )
        raise HTTPException(status_code=401, detail="账号或密码错误")
    if (row["status"] or "active") != "active":
        audit.log_event("login_fail", username=row["username"], ip=ip, detail="disabled")
        raise HTTPException(status_code=403, detail="账号已停用，请联系管理员")
    return {
        "username": row["username"],
        "role": row["role"],
        "must_change_password": bool(row["must_change_password"]),
    }


def issue_token(username: str, role: str, token_version: int = 0) -> str:
    payload = {
        "sub": username,
        "role": role,
        # 改密/停用时自增；token 里的值与库不一致即视为失效
        "tv": int(token_version or 0),
        "exp": datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS),
    }
    return jwt.encode(payload, _get_secret(), algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, _get_secret(), algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录") from exc


def _load_account(username: str) -> Optional[dict]:
    """读取账号当前状态。每次请求查一次库，是为了让「停用/改密」立即生效。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT username, role, status, must_change_password, token_version"
            " FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    return dict(row) if row else None


def get_current_user(
    request: Request,
    authorization: Annotated[Optional[str], Header()] = None,
    token: Annotated[Optional[str], Query()] = None,
) -> dict:
    """解析并校验登录态。

    除签名与过期时间外，还校验三件事（都要求查库）：

    1. 账号仍存在且未停用——停用后旧 token 立即失效；
    2. token 里的 ``tv`` 与库中 ``token_version`` 一致——改密后旧 token 失效；
    3. 处于「首次登录必须改密」时，只放行白名单端点。

    单机 SQLite 一次本地查询不到 0.1ms，换来的是权限变更即时生效。
    """
    raw = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    elif token:
        raw = token
    if not raw:
        raise HTTPException(status_code=401, detail="未登录")
    payload = decode_token(raw)
    username = payload.get("sub", "")
    account = _load_account(username)
    if not account:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    if (account["status"] or "active") != "active":
        # 用 401 而不是 403：前端只对 401 做「清 token 回登录页」，
        # 403 会让被停用的用户卡在工作台里反复看到报错。准确原因留给登录接口说。
        raise HTTPException(status_code=401, detail="账号已停用，请联系管理员")
    if int(payload.get("tv", 0)) != int(account["token_version"] or 0):
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")
    if account["must_change_password"] and request.url.path not in MUST_CHANGE_PASSWORD_ALLOWLIST:
        raise HTTPException(status_code=403, detail="首次登录请先修改密码")
    return {
        "username": account["username"],
        "role": account["role"],
        "must_change_password": bool(account["must_change_password"]),
    }


def require_role(*roles: str):
    def dependency(
        request: Request,
        authorization: Annotated[Optional[str], Header()] = None,
        token: Annotated[Optional[str], Query()] = None,
    ) -> dict:
        user = get_current_user(request, authorization, token)
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="当前角色无权限执行该操作")
        return user

    return dependency


# ---------- 用户管理（管理员接口使用） ----------

def list_users() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT username, role, status, created_at, last_login_at, phone_masked"
            " FROM users ORDER BY id"
        ).fetchall()
    return [
        {
            "username": row["username"],
            "role": row["role"],
            "role_label": ROLE_LABELS.get(row["role"], row["role"]),
            "status": row["status"] or "active",
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"] or "",
            # 只给掩码：管理员据此判断「这个账号能不能用手机号登录」，
            # 需要完整号码时走申请单的核验接口（会留审计）。
            "phone_masked": row["phone_masked"] or "",
        }
        for row in rows
    ]


def create_user(
    username: str, password: str, role: str, *, actor: str = "", ip: str = ""
) -> dict:
    # 与自助注册走同一套规则：管理员手动建号也不该能造出「张 三」这种账号
    username = validate_username(username)
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    if role not in ROLES:
        raise HTTPException(status_code=400, detail="角色必须为 admin / operator / reviewer")
    salt = secrets.token_hex(16)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, salt, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (username, _hash_password(password, salt), salt, role, now),
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail="用户名已存在") from exc
    audit.log_event("create_user", username=username, actor=actor or username, ip=ip, detail=f"role={role}")
    return {"username": username, "role": role, "role_label": ROLE_LABELS[role]}


def reset_password(username: str, password: str, *, actor: str = "", ip: str = "") -> None:
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    salt = secrets.token_hex(16)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with get_conn() as conn:
        updated = conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, password_changed_at = ? WHERE username = ?",
            (_hash_password(password, salt), salt, now, username),
        ).rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="用户不存在")
    audit.log_event("password_reset", username=username, actor=actor or username, ip=ip)


def delete_user(username: str, operator: str, *, ip: str = "") -> None:
    if username == operator:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    with get_conn() as conn:
        row = conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="用户不存在")
        if row["role"] == "admin":
            admin_count = conn.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"]
            if admin_count <= 1:
                raise HTTPException(status_code=400, detail="至少保留一名管理员")
        conn.execute("DELETE FROM users WHERE username = ?", (username,))
    # 账号行已删除，事件保留：审计能回答「谁删了哪个账号」
    audit.log_event("delete_user", username=username, actor=operator, ip=ip, detail=f"role={row['role']}")

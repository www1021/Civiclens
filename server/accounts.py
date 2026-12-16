"""注册申请、审批与账号生命周期（P7）。

## 边界（这是整个模块的核心设计）

**注册只写 ``registration_requests``，不写 ``users``。** 待审状态不是账号，
因此「注册成功」不等于「能登录」——身份（你是谁）与授权（你能干什么）分成
两步走，避免「填完表单就能看政务材料」。

审批通过那一刻才建号，并置 ``must_change_password=1``：初始密码由系统随机
生成，**以 Fernet 密文随申请记录保存**（``initial_password_enc``），申请人可在
「查询申请进度」页**输入申请时的手机号**自助查看，不必等管理员电话通知；
首次登录必须先改密，改密成功即清空这串密文。改密后 ``token_version`` 自增，
旧 token 立即失效。

## 手机号怎么存

三列分工，都**不存明文可读值**：

- ``phone_hash``：HMAC-SHA256，确定性，用于唯一索引查重；
- ``phone_masked``：``138****1234``，列表展示；
- ``phone_enc``：Fernet 对称加密，管理员核验身份时按需解密。

加密密钥来自 ``CITY_PHONE_KEY`` 环境变量；未配置时自动生成到
``server/.phone_key``（权限 0600、已 gitignore），**不写进数据库**——否则
库文件被单独拷走就能解密，等于没加密。密钥不可用时 ``phone_enc`` 留空，
系统仍然可用，只是管理员只能看到掩码（降级不报错、不写明文）。

## 为什么不做短信验证

本系统默认内网单机部署，发不出短信；且短信只证明「号码可用」，不证明
「这个人是被允许看材料的」。真正的门是管理员审批。接口层预留了
``VerificationProvider`` 的位置，将来能接而不改表结构。
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import HTTPException

from . import audit
# 账号名校验只留一份，放在 auth.py：自助注册与管理员建号必须同一条规则，
# 否则会出现「注册不让填、管理员却能建」这种自相矛盾。
from .auth import (  # noqa: F401  （USERNAME_RE 保留导出，供脚本/测试引用）
    ROLE_LABELS,
    ROLES,
    USERNAME_MAX,
    USERNAME_RE,
    hash_password,
    normalize_username,
    validate_username,
)
from .database import PROJECT_ROOT, get_conn

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
NAME_MAX = 32
DEPARTMENT_MAX = 64
EMPLOYEE_NO_MAX = 32
REASON_MAX = 500

# 排除 0O1lI 等易混字符，避免管理员念错、用户输错
INITIAL_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
INITIAL_PASSWORD_LENGTH = 12

PHONE_KEY_PATH = PROJECT_ROOT / "server" / ".phone_key"

STATUS_LABELS = {
    "pending": "待审批",
    "approved": "已通过",
    "rejected": "已驳回",
    "cancelled": "已撤销",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- 手机号：哈希 / 掩码 / 加密 ----------

def _fernet():
    """构造 Fernet；cryptography 缺失或密钥不可用时返回 None（优雅降级）。"""
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None

    raw = os.environ.get("CITY_PHONE_KEY", "").strip()
    if raw:
        key = raw.encode()
    else:
        try:
            if PHONE_KEY_PATH.exists():
                key = PHONE_KEY_PATH.read_bytes().strip()
            else:
                key = Fernet.generate_key()
                PHONE_KEY_PATH.write_bytes(key)
                os.chmod(PHONE_KEY_PATH, 0o600)
        except OSError:
            return None
    try:
        return Fernet(key)
    except Exception:  # noqa: BLE001 - 密钥格式不对时降级，不让注册流程挂掉
        return None


def hash_phone(phone: str) -> str:
    """HMAC-SHA256（密钥来自手机的加密密钥），用于查重与唯一索引。"""
    import hashlib
    import hmac

    key = os.environ.get("CITY_PHONE_KEY", "").strip().encode() or b"city-data-governance-phone"
    return hmac.new(key, phone.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_phone(phone: str) -> str:
    """138****1234。长度不足 7 位时整体打码，避免漏出原文。"""
    if len(phone) < 7:
        return "*" * len(phone)
    return f"{phone[:3]}****{phone[-4:]}"


def encrypt_phone(phone: str) -> str:
    """加密手机号，供管理员核验时解密；密钥不可用则返回空串。"""
    return encrypt_secret(phone)


def decrypt_phone(token: str) -> str:
    """解密失败返回空串，不抛异常（前端会提示「无法解密」）。"""
    return decrypt_secret(token)


def encrypt_secret(value: str) -> str:
    """用与手机号相同的 Fernet 加密任意敏感串；密钥不可用则返回空串。

    初始密码复用这条通道：不存明文、不写日志，只有凭手机号查到该条申请的
    请求才能解出来。
    """
    f = _fernet()
    if f is None:
        return ""
    try:
        return f.encrypt(value.encode("utf-8")).decode("ascii")
    except Exception:  # noqa: BLE001
        return ""


def decrypt_secret(token: str) -> str:
    """解密失败返回空串，不抛异常。"""
    if not token:
        return ""
    f = _fernet()
    if f is None:
        return ""
    try:
        return f.decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


# ---------- 校验 ----------

def validate_password(password: str) -> str:
    """与既有 ``create_user`` 口径一致（≥6 位），不在这里悄悄提高门槛。"""
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    return password


def validate_phone(phone: str) -> str:
    phone = (phone or "").strip().replace(" ", "").replace("-", "")
    if not PHONE_RE.match(phone):
        raise HTTPException(status_code=400, detail="请输入 11 位中国大陆手机号")
    return phone


def random_initial_password() -> str:
    """12 位随机初始密码（排除易混字符）。"""
    return "".join(secrets.choice(INITIAL_PASSWORD_ALPHABET) for _ in range(INITIAL_PASSWORD_LENGTH))


def _new_request_no() -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"REG-{day}-{secrets.token_hex(3).upper()}"


def username_taken(username: str) -> bool:
    """账号是否已被占用（正式账号或待审申请）。"""
    username = normalize_username(username)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            return True
        row = conn.execute(
            "SELECT 1 FROM registration_requests WHERE username = ? AND status = 'pending'",
            (username,),
        ).fetchone()
        return row is not None


# ---------- 注册与查询 ----------

def submit_registration(
    *,
    username: str,
    real_name: str,
    employee_no: str,
    department: str,
    phone: str,
    reason: str,
    ip: str = "",
) -> dict:
    """提交注册申请。**不创建账号**，只落一条待审记录。

    故意不接收密码：密码由审批通过时系统生成初始值，避免「密码先设好、
    审批只是走个形式」的错觉。
    """
    username = validate_username(username)
    real_name = (real_name or "").strip()
    department = (department or "").strip()
    if not real_name:
        raise HTTPException(status_code=400, detail="请填写姓名")
    if len(real_name) > NAME_MAX:
        raise HTTPException(status_code=400, detail=f"姓名不能超过 {NAME_MAX} 字")
    if not department:
        raise HTTPException(status_code=400, detail="请填写所属部门")
    if len(department) > DEPARTMENT_MAX:
        raise HTTPException(status_code=400, detail=f"部门不能超过 {DEPARTMENT_MAX} 字")
    employee_no = (employee_no or "").strip()
    if len(employee_no) > EMPLOYEE_NO_MAX:
        raise HTTPException(status_code=400, detail=f"工号不能超过 {EMPLOYEE_NO_MAX} 字")
    reason = (reason or "").strip()
    if len(reason) > REASON_MAX:
        raise HTTPException(status_code=400, detail=f"申请理由不能超过 {REASON_MAX} 字")
    phone = validate_phone(phone)

    if username_taken(username):
        raise HTTPException(status_code=409, detail="该账号已被占用，请换一个")

    phone_hash = hash_phone(phone)
    now = _now()

    with get_conn() as conn:
        exists = conn.execute(
            "SELECT request_no FROM registration_requests WHERE phone_hash = ? AND status = 'pending'",
            (phone_hash,),
        ).fetchone()
        if exists:
            raise HTTPException(
                status_code=409,
                detail="该手机号已提交过申请，请等待审批或凭手机号查询进度",
            )

        # 受理号极小概率冲突时重试；唯一索引兜底
        for _ in range(5):
            request_no = _new_request_no()
            try:
                conn.execute(
                    "INSERT INTO registration_requests ("
                    " request_no, username, real_name, employee_no, department,"
                    " phone_hash, phone_masked, phone_enc, reason, status, submitted_at, submit_ip"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (
                        request_no,
                        username,
                        real_name,
                        employee_no,
                        department,
                        phone_hash,
                        mask_phone(phone),
                        encrypt_phone(phone),
                        reason,
                        now,
                        (ip or "")[:64],
                    ),
                )
                break
            except Exception as exc:  # noqa: BLE001
                # 唯一索引冲突有两种：手机号重复、账号名重复（并发情况）
                message = str(exc)
                if "phone_hash" in message:
                    raise HTTPException(status_code=409, detail="该手机号已提交过申请") from exc
                if "username" in message:
                    raise HTTPException(status_code=409, detail="该账号已有待审申请") from exc
                continue
        else:
            raise HTTPException(status_code=500, detail="受理号生成失败，请重试")

    audit.log_event(
        "register",
        username=username,
        actor=username,
        ip=ip,
        detail=f"request_no={request_no} department={department}",
    )
    return {
        "request_no": request_no,
        "status": "pending",
        "status_label": STATUS_LABELS["pending"],
        "submitted_at": now,
        "message": "申请已提交，请等待管理员审批。凭申请时填写的手机号可查询进度。",
    }


def _password_block(row) -> dict:
    """审批通过后把初始密码交给申请人。

    只有「凭手机号查询」这一条路径会走到这里——手机号本身就是查询凭据，
    不再额外要后四位（那会变回「记两个东西」的复杂度）。三种情况不给密码：
    已改密（密码已经换了，给了只会更困惑）、没有密文（升级前的旧申请）、
    密钥不可用（解不出来）。
    """
    # 已经改过密码的人不该再看到初始密码
    if row["password_changed_at"]:
        return {
            "password_available": False,
            "password_hint": "你已修改过密码，初始密码已失效。请用自己设置的密码登录；忘记可联系管理员重置。",
        }

    if not row["initial_password_enc"]:
        return {
            "password_available": False,
            "password_hint": "这条申请没有保存初始密码（可能是升级前的旧申请）。请联系管理员重置密码。",
        }

    password = decrypt_secret(row["initial_password_enc"])
    if not password:
        return {
            "password_available": False,
            "password_hint": "初始密码无法解密（密钥已变更）。请联系管理员重置密码。",
        }

    audit.log_event(
        "password_viewed",
        username=row["username"],
        actor=row["request_no"],
        detail="applicant self-service (phone lookup)",
    )
    return {
        "password_available": True,
        "initial_password": password,
        "password_hint": "登录后系统会要求你立即设置新密码。",
    }


def get_registration_status(phone: str) -> dict:
    """匿名按手机号查申请进度（审批通过时一并给初始密码）。

    为什么用手机号而不是受理号：受理号是随机串（REG-20261110-A1B2C3），
    用户抄不下也记不住，最后还是要打电话问管理员；手机号本来就记住了。
    代价是「知道手机号的人能看到这条申请的状态和初始密码」，所以这里
    只回最新一条、不回姓名与申请理由，并靠限流挡枚举；初始密码在首次
    登录时强制改密，可被利用的窗口很短。
    """
    phone = validate_phone(phone)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.request_no, r.status, r.submitted_at, r.decided_at, r.decision_note,"
            " r.username, r.initial_password_enc,"
            " u.password_changed_at"
            " FROM registration_requests r LEFT JOIN users u ON u.id = r.user_id"
            " WHERE r.phone_hash = ?"
            " ORDER BY r.id DESC LIMIT 1",
            (hash_phone(phone),),
        ).fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail="没有查到该手机号提交的申请，请确认与申请时填写的一致",
        )
    status = row["status"]
    result = {
        "request_no": row["request_no"],
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "submitted_at": row["submitted_at"],
        "decided_at": row["decided_at"],
        # 驳回理由对申请人可见；通过时不回内部备注
        "decision_note": row["decision_note"] if status == "rejected" else "",
    }
    if status == "approved":
        result.update(_password_block(row))
    return result


def reissue_initial_password(request_no: str, *, actor: str = "system", ip: str = "") -> dict:
    """为「审批通过但没保存初始密码」的旧申请补发一串初始密码。

    背景：自助查看是后加的能力，之前审批只把密码回给管理员一次、不落库，这类
    旧申请在查询页会显示「没有保存初始密码」。补发把这串补上，申请人自己就能取。

    只处理**从未改过密码**的账号：``password_changed_at`` 非空说明本人已在用自己
    设的密码，覆盖它等于把人挡在门外，直接拒绝。补发会重置账号密码、置
    ``must_change_password=1``（旧 token 立即失效），并在审计里留痕（不写明文）。
    """
    request_no = (request_no or "").strip().upper()
    now = _now()
    password = random_initial_password()
    salt = secrets.token_hex(16)

    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.id, r.request_no, r.status, r.user_id, r.username,"
            " u.password_changed_at, u.token_version"
            " FROM registration_requests r LEFT JOIN users u ON u.id = r.user_id"
            " WHERE r.request_no = ?",
            (request_no,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到该申请")
        if row["status"] != "approved" or not row["user_id"]:
            raise HTTPException(status_code=409, detail="只有已通过审批的申请才能补发初始密码")
        if row["password_changed_at"]:
            raise HTTPException(
                status_code=409,
                detail="该账号已改过密码，不能补发；如需强制重置请用「用户管理 → 重置密码」",
            )

        version = int(row["token_version"] or 0) + 1
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 1,"
            " password_changed_at = '', token_version = ? WHERE id = ?",
            (hash_password(password, salt), salt, version, row["user_id"]),
        )
        conn.execute(
            "UPDATE registration_requests SET initial_password_enc = ? WHERE id = ?",
            (encrypt_secret(password), row["id"]),
        )

    audit.log_event(
        "password_reissue",
        username=row["username"],
        actor=actor,
        ip=ip,
        detail=f"request_no={request_no} at={now}",
    )
    return {
        "request_no": row["request_no"],
        "username": row["username"],
        "initial_password": password,
    }


def list_registrations(*, status: str = "", limit: int = 100) -> list[dict]:
    """管理员查看申请列表（手机号只回掩码）。"""
    sql = (
        "SELECT id, request_no, username, real_name, employee_no, department,"
        " phone_masked, reason, status, submitted_at, decided_by, decided_at,"
        " decision_note, granted_role FROM registration_requests"
    )
    params: list[str] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY submitted_at DESC LIMIT ?"
    params.append(str(max(1, min(limit, 500))))

    with get_conn() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [
        {
            "id": row["id"],
            "request_no": row["request_no"],
            "username": row["username"],
            "real_name": row["real_name"],
            "employee_no": row["employee_no"],
            "department": row["department"],
            "phone_masked": row["phone_masked"],
            "reason": row["reason"],
            "status": row["status"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "submitted_at": row["submitted_at"],
            "decided_by": row["decided_by"],
            "decided_at": row["decided_at"],
            "decision_note": row["decision_note"],
            "granted_role": row["granted_role"],
        }
        for row in rows
    ]


def reveal_phone(request_id: int, actor: str, ip: str = "") -> dict:
    """管理员按需解密手机号（用于电话核验），并留一条审计。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT phone_enc, phone_masked FROM registration_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="未找到该申请")
    phone = decrypt_phone(row["phone_enc"])
    audit.log_event(
        "phone_reveal",
        username="",
        actor=actor,
        ip=ip,
        detail=f"request_id={request_id}",
    )
    if not phone:
        raise HTTPException(
            status_code=409,
            detail="该申请未保存完整手机号（加密密钥未配置），请让申请人报出号码后核对后四位",
        )
    return {"phone": phone}


# ---------- 审批 ----------

def approve_registration(
    request_id: int,
    *,
    actor: str,
    role: str = "operator",
    note: str = "",
    ip: str = "",
) -> dict:
    """批准申请：建号 + 生成初始密码 + 强制首次改密。

    初始密码以 Fernet 密文随申请记录保存（``initial_password_enc``），
    申请人可在「查询申请进度」页输入手机号自助查看，
    不必等管理员电话通知。响应里仍回一次明文，方便管理员当面/电话告知。
    不写日志。
    """
    if role not in ROLES:
        raise HTTPException(status_code=400, detail="角色必须为 admin / operator / reviewer")
    if actor and role == "admin":
        # 允许，但审计里留痕：谁批的、批了什么角色
        pass

    now = _now()
    initial_password = random_initial_password()
    salt = secrets.token_hex(16)

    with get_conn() as conn:
        req = conn.execute(
            "SELECT * FROM registration_requests WHERE id = ?", (request_id,)
        ).fetchone()
        if not req:
            raise HTTPException(status_code=404, detail="未找到该申请")
        if req["status"] != "pending":
            raise HTTPException(
                status_code=409,
                detail=f"该申请已是「{STATUS_LABELS.get(req['status'], req['status'])}」，不能重复审批",
            )

        username = req["username"]
        # 同一管理员不能批准自己提交的申请（避免自批自用）
        if req["real_name"] and actor and req["username"] == actor:
            raise HTTPException(status_code=400, detail="不能审批自己提交的申请")

        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise HTTPException(status_code=409, detail="账号名已被其他用户占用，请驳回后重新申请")

        # 手机号登录靠「HMAC 命中 users.phone_hash」，所以建号时要把申请单的号码
        # 哈希一起带过来。优先用密文解密后重算：申请单可能很久以前提交，期间若
        # 换过 CITY_PHONE_KEY，旧 hash 与当前密钥对不上，用户拿手机号会登不进来。
        # 解不出（密钥不可用 / 老数据没存密文）时退回申请单原值——总比没有好。
        phone_hash = req["phone_hash"] or ""
        plain_phone = decrypt_phone(req["phone_enc"] or "")
        if plain_phone:
            phone_hash = hash_phone(plain_phone)

        try:
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, salt, role, created_at,"
                " phone_masked, phone_hash, status, must_change_password,"
                " password_changed_at, token_version)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 1, '', 0) RETURNING id",
                (
                    username,
                    hash_password(initial_password, salt),
                    salt,
                    role,
                    now,
                    req["phone_masked"],
                    phone_hash,
                ),
            )
            new_user_id = int(cursor.fetchone()["id"])
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=409, detail="创建账号失败：账号名可能已存在") from exc

        conn.execute(
            "UPDATE registration_requests SET status = 'approved', decided_by = ?,"
            " decided_at = ?, decision_note = ?, granted_role = ?, user_id = ?,"
            " initial_password_enc = ?"
            " WHERE id = ?",
            (
                actor,
                now,
                (note or "")[:500],
                role,
                new_user_id,
                encrypt_secret(initial_password),
                request_id,
            ),
        )

    audit.log_event(
        "approve",
        username=username,
        actor=actor,
        ip=ip,
        detail=f"request_no={req['request_no']} role={role}",
    )
    return {
        "username": username,
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "request_no": req["request_no"],
        "initial_password": initial_password,
        "message": "账号已创建。本人可在「查询申请进度」页输入手机号查看初始密码；首次登录必须修改密码。",
    }


def reject_registration(request_id: int, *, actor: str, note: str, ip: str = "") -> dict:
    """驳回申请。理由必填——申请人要能看到为什么被拒。"""
    note = (note or "").strip()
    if len(note) < 2:
        raise HTTPException(status_code=400, detail="请填写驳回理由（至少 2 个字）")

    now = _now()
    with get_conn() as conn:
        req = conn.execute(
            "SELECT request_no, username, status FROM registration_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if not req:
            raise HTTPException(status_code=404, detail="未找到该申请")
        if req["status"] != "pending":
            raise HTTPException(status_code=409, detail="该申请已处理，不能重复驳回")
        conn.execute(
            "UPDATE registration_requests SET status = 'rejected', decided_by = ?,"
            " decided_at = ?, decision_note = ? WHERE id = ?",
            (actor, now, note[:500], request_id),
        )

    audit.log_event(
        "reject",
        username=req["username"],
        actor=actor,
        ip=ip,
        detail=f"request_no={req['request_no']} reason={note[:100]}",
    )
    return {"request_no": req["request_no"], "status": "rejected", "message": "已驳回"}


# ---------- 登录后的账号操作 ----------

def find_user_by_phone(phone: str) -> Optional[dict]:
    """按手机号查账号（手机号登录用）。

    只拿 HMAC 去比，明文既不进 SQL 也不进日志。命中多条时取最新建号的一条：
    老库可能残留同一号码的历史账号（删号后重新申请并审批），取最新才符合
    「现在这个号码是谁在用」的直觉。
    """
    phone_hash = hash_phone(phone)
    if not phone_hash:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE phone_hash = ? AND phone_hash <> ''"
            " ORDER BY id DESC LIMIT 1",
            (phone_hash,),
        ).fetchone()
    return dict(row) if row else None


def get_user_row(username: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def record_login_success(username: str, ip: str = "") -> None:
    with get_conn() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE username = ?", (_now(), username))
    audit.log_event("login_ok", username=username, actor=username, ip=ip)


def change_password(
    username: str, old_password: str = "", new_password: str = "", ip: str = ""
) -> int:
    """修改自己的密码，返回新的 ``token_version``。

    改密成功即视为完成「首次登录强制改密」，并让所有旧 token 失效。

    **首次登录（``must_change_password=1``）不需要旧密码**：此刻用户刚刚用初始
    密码登录过，再让他把「查询申请进度」页里那串 12 位随机码抄一遍只是徒增失败率
    （复制粘贴还常带空格）。这个豁免由**服务端状态**决定，前端传什么参数都影响不了；
    已改过密的账号（``must_change_password=0``）仍然必须校验原密码——否则任何拿到
    有效 token 的人都能改密把本人锁在外面。

    即使免旧密码，也仍拦「新密码与当前密码相同」：否则用户把初始密码原样再设一遍，
    状态变成「已改密」而密码没变，等于空转。
    """
    from .auth import verify_password

    new_password = validate_password(new_password)
    row = get_user_row(username)
    if not row:
        raise HTTPException(status_code=404, detail="用户不存在")

    first_login = bool(row["must_change_password"])
    if first_login:
        if verify_password(new_password, row["salt"], row["password_hash"]):
            raise HTTPException(status_code=400, detail="新密码不能与初始密码相同")
    else:
        if not verify_password(old_password, row["salt"], row["password_hash"]):
            raise HTTPException(status_code=401, detail="原密码不正确")
        if old_password == new_password:
            raise HTTPException(status_code=400, detail="新密码不能与原密码相同")

    salt = secrets.token_hex(16)
    version = int(row.get("token_version") or 0) + 1
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, must_change_password = 0,"
            " password_changed_at = ?, token_version = ? WHERE username = ?",
            (hash_password(new_password, salt), salt, _now(), version, username),
        )
        # 初始密码用完即焚：改密后它已经无效，留着只会让查询页继续显示一个假密码。
        conn.execute(
            "UPDATE registration_requests SET initial_password_enc = ''"
            " WHERE user_id = (SELECT id FROM users WHERE username = ?)",
            (username,),
        )
    audit.log_event(
        "password_change",
        username=username,
        actor=username,
        ip=ip,
        # 留痕「这次没校验旧密码」，事后审计能区分「本人操作」与「token 被冒用」
        detail="first_login" if first_login else "",
    )
    return version


def set_status(username: str, status: str, *, actor: str, ip: str = "") -> None:
    """启用/停用账号。停用同时自增 ``token_version``，让在线会话立即失效。"""
    if status not in {"active", "disabled"}:
        raise HTTPException(status_code=400, detail="状态只能是 active 或 disabled")
    if status == "disabled" and actor == username:
        # 否则管理员会把自己锁在系统外，且没有界面可以恢复
        raise HTTPException(status_code=400, detail="不能停用当前登录的账号")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT role, token_version FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="用户不存在")
        if row["role"] == "admin" and status == "disabled":
            admins = conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND status = 'active'"
            ).fetchone()["n"]
            if admins <= 1:
                raise HTTPException(status_code=400, detail="至少保留一名启用状态的管理员")
        conn.execute(
            "UPDATE users SET status = ?, token_version = ? WHERE username = ?",
            (status, int(row["token_version"] or 0) + 1, username),
        )
    audit.log_event("enable" if status == "active" else "disable", username=username, actor=actor, ip=ip)

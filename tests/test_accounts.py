"""P7 账号体系测试：注册申请 → 管理员审批 → 强制改密 → 权限边界。

覆盖的核心契约：
- 注册只落申请单，**不建账号**，pending 无法登录；
- 审批通过才建号，返回一次性初始密码，账号带 must_change_password；
- 未改密前除白名单端点外一律 403（服务端硬校验，不靠前端跳转）；
- 改密后旧 token 立即失效（token_version）；
- 停用账号后旧 token 立即失效；
- 手机号只存哈希与掩码，明文加密后需管理员显式解密且留审计。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from server import accounts, ratelimit
from server.app import app

_TEST_KEY = Fernet.generate_key().decode()
_PHONE = "13800138000"


class AccountTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-accounts-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        # 固定加密密钥，避免测试往仓库写 server/.phone_key
        self.env_patch = mock.patch.dict(os.environ, {"CITY_PHONE_KEY": _TEST_KEY})
        self.db_patch.start()
        self.upload_patch.start()
        self.env_patch.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.env_patch.stop()
        self.upload_patch.stop()
        self.db_patch.stop()
        self._tmp.cleanup()

    # ---------- 辅助 ----------

    def login(self, username: str, password: str):
        return self.client.post(
            "/api/auth/login", json={"username": username, "password": password}
        )

    def admin_token(self) -> str:
        response = self.login("admin", "admin123")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def submit(self, **overrides):
        body = {
            "username": "zhangsan",
            "real_name": "张三",
            "employee_no": "G001",
            "department": "财政金融部门",
            "phone": _PHONE,
            "reason": "需要审查本单位材料",
        }
        body.update(overrides)
        return self.client.post("/api/auth/register", json=body)

    def pending_id(self, token: str, username: str = "") -> int:
        response = self.client.get(
            "/api/admin/registrations?status=pending", headers=self.auth(token)
        )
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()["registrations"]
        if username:
            rows = [r for r in rows if r["username"] == username]
        self.assertTrue(rows, "应有待审申请")
        return rows[0]["id"]

    def approve(self, token: str, request_id: int, role: str = "operator"):
        return self.client.post(
            f"/api/admin/registrations/{request_id}/approve",
            json={"role": role, "note": "已电话核实"},
            headers=self.auth(token),
        )


class RegistrationTest(AccountTestCase):
    def test_register_creates_request_but_not_user(self):
        response = self.submit()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "pending")
        self.assertTrue(body["request_no"].startswith("REG-"))

        # 关键：users 表里没有这个账号
        self.assertIsNone(accounts.get_user_row("zhangsan"))

        # 待审状态无法登录（账号根本不存在）
        self.assertEqual(self.login("zhangsan", "whatever").status_code, 401)

    def test_duplicate_phone_rejected(self):
        self.assertEqual(self.submit().status_code, 200)
        second = self.submit(username="lisi", phone=_PHONE)
        self.assertEqual(second.status_code, 409)
        self.assertIn("手机号", second.json()["detail"])

    def test_invalid_phone_rejected(self):
        self.assertEqual(self.submit(phone="12345").status_code, 400)

    def test_username_conflicts_with_existing_user(self):
        self.assertEqual(self.submit(username="admin").status_code, 409)

    def test_status_query_only_returns_state(self):
        request_no = self.submit().json()["request_no"]
        response = self.client.get("/api/auth/register-status", params={"phone": _PHONE})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["request_no"], request_no)
        # 不泄露姓名、手机号与申请理由
        self.assertNotIn("real_name", body)
        self.assertNotIn("phone", body)
        self.assertNotIn("reason", body)
        self.assertNotIn(_PHONE, response.text)

    def test_unknown_phone_returns_404(self):
        self.assertEqual(
            self.client.get("/api/auth/register-status", params={"phone": "13900000000"}).status_code,
            404,
        )

    def test_malformed_phone_rejected(self):
        self.assertEqual(
            self.client.get("/api/auth/register-status", params={"phone": "12345"}).status_code,
            400,
        )


class ApprovalTest(AccountTestCase):
    def test_approve_creates_user_with_initial_password(self):
        self.submit()
        token = self.admin_token()
        response = self.approve(token, self.pending_id(token))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["username"], "zhangsan")
        self.assertEqual(len(body["initial_password"]), accounts.INITIAL_PASSWORD_LENGTH)

        # 账号已建，且标记必须改密
        row = accounts.get_user_row("zhangsan")
        self.assertIsNotNone(row)
        self.assertEqual(row["must_change_password"], 1)
        self.assertEqual(row["status"], "active")

        # 初始密码能登录，但返回 must_change_password
        login = self.login("zhangsan", body["initial_password"])
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["must_change_password"])

    def test_initial_password_not_stored_in_plaintext(self):
        self.submit()
        token = self.admin_token()
        initial = self.approve(token, self.pending_id(token)).json()["initial_password"]
        row = accounts.get_user_row("zhangsan")
        self.assertNotIn(initial, row["password_hash"])
        self.assertNotIn(initial, row["salt"])

    def test_must_change_password_blocks_other_endpoints(self):
        self.submit()
        token = self.admin_token()
        initial = self.approve(token, self.pending_id(token)).json()["initial_password"]
        new_token = self.login("zhangsan", initial).json()["token"]

        # 白名单内可访问
        self.assertEqual(self.client.get("/api/auth/me", headers=self.auth(new_token)).status_code, 200)
        # 其余一律 403，而不是靠前端跳转
        blocked = self.client.get("/api/tasks", headers=self.auth(new_token))
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("修改密码", blocked.json()["detail"])

    def test_change_password_returns_new_token_and_invalidates_old(self):
        self.submit()
        admin = self.admin_token()
        initial = self.approve(admin, self.pending_id(admin)).json()["initial_password"]
        old_token = self.login("zhangsan", initial).json()["token"]

        changed = self.client.post(
            "/api/auth/change-password",
            json={"old_password": initial, "new_password": "newpass123"},
            headers=self.auth(old_token),
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        new_token = changed.json()["token"]

        # 旧 token 立即失效（token_version 不一致）
        self.assertEqual(self.client.get("/api/tasks", headers=self.auth(old_token)).status_code, 401)
        # 新 token 可用
        self.assertEqual(self.client.get("/api/tasks", headers=self.auth(new_token)).status_code, 200)

        # 新密码可登录，旧密码不可
        self.assertEqual(self.login("zhangsan", "newpass123").status_code, 200)
        self.assertEqual(self.login("zhangsan", initial).status_code, 401)

    def test_operator_cannot_approve(self):
        self.submit()
        operator = self.login("operator", "operator123").json()["token"]
        response = self.approve(operator, self.pending_id(self.admin_token()))
        self.assertEqual(response.status_code, 403)

    def test_reject_requires_reason_and_blocks_login(self):
        self.submit()
        admin = self.admin_token()
        request_id = self.pending_id(admin)

        empty = self.client.post(
            f"/api/admin/registrations/{request_id}/reject",
            json={"note": ""},
            headers=self.auth(admin),
        )
        self.assertEqual(empty.status_code, 400)

        ok = self.client.post(
            f"/api/admin/registrations/{request_id}/reject",
            json={"note": "工号无法核实"},
            headers=self.auth(admin),
        )
        self.assertEqual(ok.status_code, 200)
        self.assertIsNone(accounts.get_user_row("zhangsan"))

        # 驳回理由对申请人可见（凭手机号查）
        body = self.client.get("/api/auth/register-status", params={"phone": _PHONE}).json()
        self.assertEqual(body["status"], "rejected")
        self.assertEqual(body["decision_note"], "工号无法核实")

    def test_cannot_approve_twice(self):
        self.submit()
        token = self.admin_token()
        request_id = self.pending_id(token)
        self.assertEqual(self.approve(token, request_id).status_code, 200)
        self.assertEqual(self.approve(token, request_id).status_code, 409)


class AccountStatusTest(AccountTestCase):
    def test_disabled_account_token_invalid(self):
        self.submit()
        admin = self.admin_token()
        initial = self.approve(admin, self.pending_id(admin)).json()["initial_password"]
        token = self.login("zhangsan", initial).json()["token"]

        accounts.set_status("zhangsan", "disabled", actor="admin")
        # 停用后旧 token 立即失效。用 401 而不是 403：前端只对 401 做「清 token 回登录页」，
        # 否则被停用的用户会卡在工作台里反复看到报错。
        self.assertEqual(self.client.get("/api/auth/me", headers=self.auth(token)).status_code, 401)
        # 重新登录时给明确原因
        self.assertEqual(self.login("zhangsan", initial).status_code, 403)

    def test_cannot_disable_last_admin(self):
        # actor 不是本人，绕过「不能停用自己」这条，验证兜底规则：至少保留一名启用管理员
        with self.assertRaises(Exception) as ctx:
            accounts.set_status("admin", "disabled", actor="someone-else")
        self.assertIn("至少保留一名", str(getattr(ctx.exception, "detail", "")))


class PhoneStorageTest(AccountTestCase):
    def test_phone_is_hashed_and_masked(self):
        self.submit()
        with database_module.get_conn() as conn:
            row = conn.execute(
                "SELECT phone_hash, phone_masked, phone_enc FROM registration_requests"
            ).fetchone()
        self.assertEqual(row["phone_masked"], "138****8000")
        self.assertNotIn(_PHONE, row["phone_hash"])
        self.assertNotEqual(row["phone_enc"], _PHONE)

        # 管理员显式解密才拿得到明文
        self.assertEqual(accounts.decrypt_phone(row["phone_enc"]), _PHONE)

    def test_reveal_phone_is_audited(self):
        self.submit()
        admin = self.admin_token()
        request_id = self.pending_id(admin)
        response = self.client.post(
            f"/api/admin/registrations/{request_id}/phone", headers=self.auth(admin)
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["phone"], _PHONE)

        with database_module.get_conn() as conn:
            events = [
                r["event"]
                for r in conn.execute("SELECT event FROM auth_events ORDER BY id")
            ]
        self.assertIn("phone_reveal", events)


class AuditLogApiTest(AccountTestCase):
    """审计可见性：事件写进去之后，管理员能在界面上查到，其他人查不到。"""

    def events(self, token: str, query: str = "?limit=100") -> list[dict]:
        response = self.client.get(f"/api/admin/auth-events{query}", headers=self.auth(token))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["events"]

    def test_non_admin_cannot_read_audit(self):
        admin = self.admin_token()
        self.client.post(
            "/api/users",
            json={"username": "op9", "password": "secret123", "role": "operator"},
            headers=self.auth(admin),
        )
        op_token = self.login("op9", "secret123").json()["token"]
        response = self.client.get("/api/admin/auth-events", headers=self.auth(op_token))
        self.assertEqual(response.status_code, 403)

    def test_requires_token(self):
        self.assertEqual(self.client.get("/api/admin/auth-events").status_code, 401)

    def test_login_success_and_failure_recorded(self):
        self.login("admin", "admin123")
        self.login("admin", "wrong-password")
        events = self.events(self.admin_token())
        names = [row["event"] for row in events]
        self.assertIn("login_ok", names)
        self.assertIn("login_fail", names)
        fail = next(row for row in events if row["event"] == "login_fail")
        self.assertEqual(fail["username"], "admin")
        self.assertEqual(fail["detail"], "bad_credentials")
        self.assertTrue(fail["ip"], "应记录来源 IP")

    def test_account_operations_recorded_and_survive_deletion(self):
        admin = self.admin_token()
        self.client.post(
            "/api/users",
            json={"username": "op8", "password": "secret123", "role": "operator"},
            headers=self.auth(admin),
        )
        self.client.post(
            "/api/users/op8/password",
            json={"password": "newsecret9"},
            headers=self.auth(admin),
        )
        self.client.delete("/api/users/op8", headers=self.auth(admin))

        events = self.events(admin)
        names = [row["event"] for row in events]
        for expected in ("create_user", "password_reset", "delete_user"):
            self.assertIn(expected, names, f"缺少 {expected} 事件")
        deleted = next(row for row in events if row["event"] == "delete_user")
        # 账号行已删除，事件仍保留，且能看出是谁删的
        self.assertEqual(deleted["username"], "op8")
        self.assertEqual(deleted["actor"], "admin")
        # 确认账号确实没了，事件没跟着消失
        users = self.client.get("/api/users", headers=self.auth(admin)).json()["users"]
        self.assertNotIn("op8", [row["username"] for row in users])

    def test_filter_by_event_and_username(self):
        admin = self.admin_token()
        self.client.post(
            "/api/users",
            json={"username": "op7", "password": "secret123", "role": "operator"},
            headers=self.auth(admin),
        )
        by_event = self.events(admin, "?event=create_user")
        self.assertTrue(by_event)
        self.assertTrue(all(row["event"] == "create_user" for row in by_event))

        by_user = self.events(admin, "?username=op7")
        self.assertTrue(by_user)
        self.assertTrue(all(row["username"] == "op7" for row in by_user))


class LoginRateLimitTest(AccountTestCase):
    def test_same_account_blocked_after_repeated_failures(self):
        for _ in range(10):
            self.login("admin", "wrong-password")
        blocked = self.login("admin", "wrong-password")
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked.headers)

    def test_other_account_on_same_ip_not_blocked(self):
        """同一出口 IP 下，一个人猜错密码不应把同事挡在门外。"""
        for _ in range(10):
            self.login("admin", "wrong-password")
        self.assertEqual(self.login("admin", "wrong-password").status_code, 429)
        self.assertEqual(self.login("operator", "operator123").status_code, 200)


class InitialPasswordSelfServiceTest(AccountTestCase):
    """审批通过后，申请人凭**申请手机号**自助查看初始密码。

    设计取舍（写进测试是为了别再改回去）：
    - 查询只凭手机号，不再要受理号 —— 受理号是随机串，用户抄不下也记不住，
      多一个输入框就多一道能卡住人的坎；
    - 初始密码以密文随申请记录保存，**明文不落库**；
    - 改密后密文被清空，查询页不再显示已失效的密码；
    - 同一手机号有多条申请时只回最新一条。
    """

    def _approved(self) -> str:
        return self._approved_request()[1]

    def _approved_request(self) -> tuple[str, str]:
        request_no = self.submit().json()["request_no"]
        token = self.admin_token()
        password = self.approve(token, self.pending_id(token)).json()["initial_password"]
        return request_no, password

    def _query(self, phone: str = _PHONE):
        return self.client.get("/api/auth/register-status", params={"phone": phone})

    def test_approved_returns_initial_password(self):
        password = self._approved()
        body = self._query().json()
        self.assertEqual(body["status"], "approved")
        self.assertTrue(body["password_available"])
        self.assertEqual(body["initial_password"], password)

    def test_pending_status_has_no_password_fields(self):
        self.submit()
        body = self._query().json()
        self.assertNotIn("initial_password", body)
        self.assertNotIn("password_available", body)

    def test_cannot_read_after_password_changed(self):
        password = self._approved()
        new_token = self.login("zhangsan", password).json()["token"]
        changed = self.client.post(
            "/api/auth/change-password",
            json={"old_password": password, "new_password": "newpass123"},
            headers=self.auth(new_token),
        )
        self.assertEqual(changed.status_code, 200, changed.text)

        body = self._query().json()
        self.assertFalse(body["password_available"])
        self.assertNotIn("initial_password", body)
        self.assertIn("已修改", body["password_hint"])

    def test_plaintext_not_stored_but_ciphertext_is(self):
        password = self._approved()
        with database_module.get_conn() as conn:
            row = conn.execute("SELECT * FROM registration_requests").fetchone()
        dumped = " ".join(str(value) for value in tuple(row) if value is not None)
        self.assertNotIn(password, dumped)
        self.assertTrue(row["initial_password_enc"])

    def test_latest_application_wins(self):
        """同一手机号被驳回后重新提交：查询回最新一条，而不是旧的驳回记录。"""
        self.submit()
        token = self.admin_token()
        self.client.post(
            f"/api/admin/registrations/{self.pending_id(token)}/reject",
            json={"note": "材料不全"},
            headers=self.auth(token),
        )
        again = self.submit().json()["request_no"]
        body = self._query().json()
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["request_no"], again)


class ReissueInitialPasswordTest(AccountTestCase):
    """旧申请（审批通过但没存密文）补发初始密码。

    这类数据是自助查看上线前留下的：密码只回给管理员一次、不落库。补发让本人
    能自己取回，但**不能覆盖用户自己设过的密码**——那是把人锁在门外。
    """

    def setUp(self):
        super().setUp()
        request_no = self.submit().json()["request_no"]
        token = self.admin_token()
        self.approved_password = self.approve(token, self.pending_id(token)).json()["initial_password"]
        self.request_no = request_no
        # 模拟升级前的旧数据：密文被抹掉，但账号还在用这串初始密码
        with database_module.get_conn() as conn:
            conn.execute("UPDATE registration_requests SET initial_password_enc = ''")

    def _query(self):
        return self.client.get("/api/auth/register-status", params={"phone": _PHONE}).json()

    def test_missing_password_is_visible_before_reissue(self):
        body = self._query()
        self.assertFalse(body["password_available"])
        self.assertNotIn("initial_password", body)

    def test_reissue_makes_password_visible_and_usable(self):
        result = accounts.reissue_initial_password(self.request_no, actor="tester")
        issued = result["initial_password"]

        body = self._query()
        self.assertTrue(body["password_available"])
        self.assertEqual(body["initial_password"], issued)

        # 补发后旧密码失效，新密码可登录且仍要求首次改密
        self.assertEqual(self.login("zhangsan", self.approved_password).status_code, 401)
        login = self.login("zhangsan", issued)
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["must_change_password"])

    def test_reissue_refuses_after_password_changed(self):
        token = self.login("zhangsan", self.approved_password).json()["token"]
        self.client.post(
            "/api/auth/change-password",
            json={"old_password": self.approved_password, "new_password": "newpass123"},
            headers=self.auth(token),
        )
        with self.assertRaises(HTTPException) as ctx:
            accounts.reissue_initial_password(self.request_no, actor="tester")
        self.assertEqual(ctx.exception.status_code, 409)

    def test_reissue_refuses_unknown_or_pending(self):
        with self.assertRaises(HTTPException) as ctx:
            accounts.reissue_initial_password("REG-19700101-AAAAAA", actor="tester")
        self.assertEqual(ctx.exception.status_code, 404)

        pending_no = self.submit(username="zhaoliu", phone="13700137000").json()["request_no"]
        with self.assertRaises(HTTPException) as ctx:
            accounts.reissue_initial_password(pending_no, actor="tester")
        self.assertEqual(ctx.exception.status_code, 409)


class ChineseUsernameTest(AccountTestCase):
    """账号名支持中文（用户反馈：内网里大家填的是姓名，不是拼音）。

    规则与字母账号一致，只是放开字符集：2-32 位、以中文或字母开头、
    中间可用数字/下划线/姓名间隔符「·」。下面这些用例同时钉住「哪些该放、
    哪些不该放」，避免以后为了放行中文顺手把空格也放进来。
    """

    def test_chinese_username_end_to_end(self):
        """中文账号能注册、能审批建号、能登录，且名字原样保留。"""
        self.assertEqual(self.submit(username="张三").status_code, 200)
        token = self.admin_token()
        created = self.approve(token, self.pending_id(token, "张三"))
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["username"], "张三")

        login = self.login("张三", created.json()["initial_password"])
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["username"], "张三")

    def test_minority_name_with_middle_dot(self):
        """「阿依古丽·买买提」这类姓名在政务场景真实存在，不能拦。"""
        self.assertEqual(self.submit(username="阿依古丽·买买提").status_code, 200)

    def test_admin_can_create_chinese_user(self):
        token = self.admin_token()
        response = self.client.post(
            "/api/users",
            json={"username": "李四", "password": "pass123456", "role": "operator"},
            headers=self.auth(token),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.login("李四", "pass123456").status_code, 200)

    def test_rejects_shape_violations(self):
        """数字开头、含空格/标点/emoji、单字、超长 一律拒绝。"""
        for bad in ("1张三", "_张三", "张三 李四", "张三！", "张三🦊", "张三·", "张", "张" * 33):
            # 注册接口有限流（进程内计数），逐个放开一次，否则会撞 429 而不是 400
            ratelimit.reset()
            response = self.submit(username=bad)
            self.assertEqual(response.status_code, 400, f"{bad!r} 应被拒绝")
            self.assertIn("账号需", response.json()["detail"])

    def test_admin_create_uses_same_rule(self):
        """管理员手动建号不能绕过规则，否则会出现「注册不让填、管理员却能建」。"""
        token = self.admin_token()
        for bad in ("张 三", "张三·"):
            response = self.client.post(
                "/api/users",
                json={"username": bad, "password": "pass123456", "role": "operator"},
                headers=self.auth(token),
            )
            self.assertEqual(response.status_code, 400, f"{bad!r} 应被拒绝")

    def test_whitespace_trimmed_on_submit_and_login(self):
        """首尾空格不该变成「两个看起来一样的账号」。"""
        self.assertEqual(self.submit(username=" 王五 ").status_code, 200)
        token = self.admin_token()
        created = self.approve(token, self.pending_id(token, "王五"))
        self.assertEqual(created.status_code, 200, created.text)
        # 登录时带空格也应该认（verify_login 会归一化）
        login = self.login(" 王五 ", created.json()["initial_password"])
        self.assertEqual(login.status_code, 200, login.text)


class PhoneLoginTest(AccountTestCase):
    """手机号登录（用户反馈：内网里记不住管理员分配的账号名）。

    钉住的契约：
    - 审批通过后「申请手机号 + 初始密码」能登录，返回的仍是账号名；
    - 号码带空格/连字符也认（从名片、文档里复制常带）；
    - 密码错、号码没注册，错误文案完全一致（不暴露号码是否已开通）；
    - 停用账号用手机号登录照样被拒；
    - 审计与限流只用掩码，明文号码既不落库也不进内存键。
    """

    def _approved(self) -> tuple[str, str]:
        token = self.admin_token()
        self.submit()
        created = self.approve(token, self.pending_id(token)).json()
        return created["username"], created["initial_password"]

    def test_phone_login_returns_account(self):
        username, password = self._approved()
        response = self.login(_PHONE, password)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["username"], username)
        self.assertEqual(response.json()["role"], "operator")

    def test_phone_with_separators(self):
        _, password = self._approved()
        for formatted in ("138-0013-8000", " 138 0013 8000 "):
            ratelimit.reset()  # 同一主体连续登录会撞限流，逐次放开
            self.assertEqual(self.login(formatted, password).status_code, 200, formatted)

    def test_username_login_still_works(self):
        username, password = self._approved()
        self.assertEqual(self.login(username, password).status_code, 200)

    def test_approve_copies_phone_hash(self):
        username, _ = self._approved()
        with database_module.get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        self.assertTrue(row["phone_hash"])
        self.assertEqual(row["phone_masked"], "138****8000")

    def test_wrong_password_matches_unknown_number(self):
        """同一号码、错密码 vs 没注册的号码，响应必须一模一样。"""
        self._approved()
        wrong = self.login(_PHONE, "wrong-password")
        unknown = self.login("13900139000", "wrong-password")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.status_code, unknown.status_code)
        self.assertEqual(wrong.json()["detail"], unknown.json()["detail"])

    def test_disabled_account_rejected_by_phone(self):
        username, password = self._approved()
        token = self.admin_token()
        self.client.put(
            f"/api/users/{username}/status",
            json={"status": "disabled"},
            headers=self.auth(token),
        )
        ratelimit.reset()
        response = self.login(_PHONE, password)
        self.assertEqual(response.status_code, 403)
        self.assertIn("已停用", response.json()["detail"])

    def test_phone_hash_does_not_expose_plaintext(self):
        """users 行与审计事件里都不能出现明文号码，审计只留掩码。"""
        self._approved()
        self.login(_PHONE, "wrong-password")
        with database_module.get_conn() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = 'zhangsan'").fetchone()
            events = conn.execute("SELECT username, detail FROM auth_events").fetchall()
        self.assertNotIn(_PHONE, " ".join(str(v) for v in tuple(user) if v is not None))
        dumped = " ".join(f"{row['username']} {row['detail']}" for row in events)
        self.assertNotIn(_PHONE, dumped)
        self.assertIn("138****8000", dumped)

    def test_admin_list_shows_masked_phone(self):
        """管理员列表给出掩码，用来判断「这个账号能不能用手机号登录」。"""
        username, _ = self._approved()
        token = self.admin_token()
        response = self.client.get("/api/users", headers=self.auth(token))
        self.assertEqual(response.status_code, 200, response.text)
        users = {item["username"]: item for item in response.json()["users"]}
        self.assertEqual(users[username]["phone_masked"], "138****8000")
        # 内置账号没绑号码，只显示账号名登录
        self.assertEqual(users["admin"]["phone_masked"], "")

    def test_login_subject_masks_phone_only(self):
        from server.auth import login_subject

        self.assertEqual(login_subject(_PHONE), "138****8000")
        self.assertEqual(login_subject("138-0013-8000"), "138****8000")
        # 用户名（含中文）原样保留：它本来就是业务标识
        self.assertEqual(login_subject("张 三"), "张 三")
        # 11 位但不是合法号段，按用户名处理，不做打码
        self.assertEqual(login_subject("12345678901"), "12345678901")


class FirstLoginPasswordTest(AccountTestCase):
    """首次登录改密不再要求输入初始密码（用户：那一步太麻烦）。

    钉住的契约：
    - 首登改密只带 ``new_password`` 即可（用户刚用初始密码登录过，再抄一遍 12 位
      随机串只是徒增失败率）；
    - 豁免由服务端 ``must_change_password`` 判定，**不是前端传参**——已改过密的账号
      再改密仍必须带旧密码，否则任何拿到有效 token 的人都能改密夺号；
    - 免旧密码时仍拦「新密码 = 初始密码」（否则密码没变、状态却变成「已改密」）；
    - 审计 detail 记 ``first_login``，事后能区分这次操作免了旧密码校验。
    """

    def _first_login_token(self) -> tuple[str, str]:
        self.submit()
        admin = self.admin_token()
        initial = self.approve(admin, self.pending_id(admin)).json()["initial_password"]
        return self.login("zhangsan", initial).json()["token"], initial

    def _change(self, token: str, payload: dict):
        return self.client.post(
            "/api/auth/change-password", json=payload, headers=self.auth(token)
        )

    def test_new_password_only(self):
        token, initial = self._first_login_token()
        response = self._change(token, {"new_password": "newpass123"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.login("zhangsan", "newpass123").status_code, 200)
        ratelimit.reset()
        self.assertEqual(self.login("zhangsan", initial).status_code, 401)

    def test_same_as_initial_rejected(self):
        token, initial = self._first_login_token()
        response = self._change(token, {"new_password": initial})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("初始密码", response.json()["detail"])

    def test_after_first_login_old_password_required(self):
        """过了首登这道门，改密就必须验旧密码——这是防「token 泄露即夺号」。"""
        token, _ = self._first_login_token()
        self.assertEqual(self._change(token, {"new_password": "newpass123"}).status_code, 200)
        fresh = self.login("zhangsan", "newpass123").json()["token"]

        rejected = self._change(fresh, {"new_password": "another123"})
        self.assertEqual(rejected.status_code, 401, rejected.text)
        self.assertIn("原密码", rejected.json()["detail"])

        ok = self._change(
            fresh, {"old_password": "newpass123", "new_password": "another123"}
        )
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_audit_records_first_login_exemption(self):
        token, _ = self._first_login_token()
        self._change(token, {"new_password": "newpass123"})
        with database_module.get_conn() as conn:
            row = conn.execute(
                "SELECT detail FROM auth_events WHERE event = 'password_change'"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(row["detail"], "first_login")


if __name__ == "__main__":
    unittest.main()

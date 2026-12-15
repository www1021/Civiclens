"""P5 标签复核：规则建议、抽样、批量、双数据源与 API 测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import server.app as app_module
import server.database as database_module
import server.label_review as label_review
from server.app import app
from server.auth import create_user

HEADERS = ["文件名", "正文片段", "正确部门", "正确类别", "是否需要复核",
           "标注来源", "模型归属强度", "备注"]


def _write(path: Path, rows: list[tuple]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(HEADERS)
    for row in rows:
        ws.append(list(row))
    wb.save(path)


def _make_base(path: Path) -> None:
    _write(path, [
        ("N00001", "云川市科学技术局关于科技金融扶持资金实施细则，融资贷款补助",
         "云川市科学技术局", "科技金融与创新扶持材料", "是", "系统初标-待人工确认", 0.53, ""),
        ("N00002", "云川大学与三峡科技合作，全球气候治理与低碳转型，海上风电太阳能",
         "教育科研部门", "科技金融与创新扶持材料", "是", "系统初标-待人工确认", 0.52, ""),
        ("N00003", "某市统计局发布季度经济运行数据，工业增加值同比增长，产业投资",
         "某市统计局", "经济统计与产业运行材料", "是", "系统初标-待人工确认", 0.50, ""),
        ("N00004", "云川市文化广电旅游体育局关于历史文化街区保护的通知，文物展览",
         "云川市文化广电旅游体育局", "文化文物与公共文化服务材料",
         "是", "系统初标-待人工确认", 0.88, ""),
    ])


def _make_supplement(path: Path) -> None:
    _write(path, [
        ("N01001", "关于进一步规范政务服务事项办理流程的通知，申报材料与审批时限",
         "某市政务服务数据管理局", "", "是", "关键词检索候选-待人工标注", "", ""),
        ("N01002", "城市更新项目施工验收与工程造价监管办法，房屋建筑质量安全",
         "某市住房和城乡建设局", "", "是", "关键词检索候选-待人工标注", "", ""),
    ])


class LabelReviewServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-label-")
        root = Path(self._tmp.name)
        self.source = root / "标注样本表.xlsx"
        self.supplement = root / "补充样本候选.xlsx"
        _make_base(self.source)
        _make_supplement(self.supplement)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", root / "test.db")
        self.source_patch = mock.patch.object(label_review, "SOURCE_PATH", self.source)
        self.supplement_patch = mock.patch.object(label_review, "SUPPLEMENT_PATH", self.supplement)
        self.export_patch = mock.patch.object(label_review, "EXPORT_DIR", root / "out")
        self.db_patch.start()
        self.source_patch.start()
        self.supplement_patch.start()
        self.export_patch.start()
        label_review.clear_cache()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self.source_patch.stop()
        self.supplement_patch.stop()
        self.export_patch.stop()
        label_review.clear_cache()
        self._tmp.cleanup()

    def test_stats_priority_and_disagreement(self):
        stats = label_review.stats("base")
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["by_priority"]["高"], 3)  # 经济统计与科技金融合并后同类同优先级
        self.assertEqual(stats["by_priority"]["中"], 0)
        self.assertEqual(stats["by_priority"]["低"], 1)
        self.assertEqual(stats["disagreement"], 1)
        self.assertIn("科教人才与科研创新材料", stats["missing_categories"])
        self.assertEqual(len(stats["missing_categories"]), 4)  # 6 类中只有 2 类有样本
        self.assertEqual(stats["coverage"]["经济产业与科技金融材料"], 3)

    def test_disagreement_sorted_first(self):
        data = label_review.items(source="base", limit=10)
        self.assertEqual(data["items"][0]["sample_id"], "N00002")
        self.assertTrue(data["items"][0]["disagreement"])
        self.assertIn("规则建议", data["items"][0]["advice"])

    def test_rule_suggestion_fields(self):
        item = label_review.items(source="base", limit=1)["items"][0]
        self.assertTrue(item["rule_top1"])
        self.assertIsInstance(item["rule_top3"], list)
        self.assertLessEqual(len(item["rule_top3"]), 3)

    def test_filter_by_disagreement(self):
        data = label_review.items(source="base", disagreement=True)
        self.assertEqual([x["sample_id"] for x in data["items"]], ["N00002"])

    def test_filter_by_priority_and_query(self):
        self.assertEqual(label_review.items(source="base", priority="低")["items"][0]["sample_id"], "N00004")
        self.assertEqual(label_review.items(source="base", query="三峡")["items"][0]["sample_id"], "N00002")

    def test_sample_plan_is_deterministic(self):
        first = {x["sample_id"] for x in label_review.items(source="base", sample_plan=True, limit=50)["items"]}
        second = {x["sample_id"] for x in label_review.items(source="base", sample_plan=True, limit=50)["items"]}
        self.assertEqual(first, second)
        self.assertIn("N00001", first)  # 高优先级全审
        self.assertIn("N00002", first)

    def test_supplement_source_items_need_label(self):
        stats = label_review.stats("supplement")
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["reviewed"], 0)
        items = label_review.items(source="supplement")
        self.assertEqual(items["total"], 2)
        self.assertEqual(items["items"][0]["category"], "")
        self.assertIn("从零标注", items["items"][0]["advice"])

    def test_confirm_and_reviewed_filter(self):
        label_review.save_decision(
            "N00002", "教育科研部门", "科教人才与科研协同材料", "correct", "tester", "误标"
        )
        self.assertEqual(label_review.stats("base")["reviewed"], 1)
        pending = label_review.items(source="base", limit=10)
        self.assertNotIn("N00002", [x["sample_id"] for x in pending["items"]])
        reviewed = label_review.items(source="base", status="reviewed")
        self.assertEqual(reviewed["items"][0]["category"], "科教人才与科研创新材料")
        self.assertEqual(reviewed["items"][0]["action"], "correct")

    def test_validation(self):
        with self.assertRaises(ValueError):
            label_review.save_decision("N00001", "某局", "不存在的类别", "confirm", "t")
        with self.assertRaises(ValueError):
            label_review.save_decision("N00001", "", "科技金融与创新扶持材料", "confirm", "t")
        with self.assertRaises(ValueError):
            label_review.save_decision("N00001", "某局", "科技金融与创新扶持材料", "bogus", "t")
        with self.assertRaises(KeyError):
            label_review.save_decision("N99999", "某局", "科技金融与创新扶持材料", "confirm", "t")

    def test_batch_decision(self):
        result = label_review.batch_decision(
            ["N01001", "N01002"], "某市政务服务数据管理局",
            "政务服务与行政通知材料", "correct", "tester", "规则建议一致", "supplement",
        )
        self.assertEqual(result["count"], 2)
        stats = label_review.stats("supplement")
        self.assertEqual(stats["reviewed"], 2)
        self.assertEqual(stats["by_category"]["公共管理与政务服务材料"], 2)
        with self.assertRaises(ValueError):
            label_review.batch_decision(["N01001"], "某局", "科技金融与创新扶持材料",
                                        "skip", "tester", source="supplement")

    def test_skip_does_not_enter_gold(self):
        label_review.save_decision("N00003", "", "", "skip", "tester")
        path = label_review.export_gold()
        wb = load_workbook(path)
        self.assertEqual(wb["金标准"].max_row, 1)  # 只有表头
        self.assertEqual(wb["全部复核记录"].max_row, 2)
        self.assertIn("类别覆盖", wb.sheetnames)
        wb.close()

    def test_export_gold_only_confirmed_and_coverage(self):
        label_review.save_decision(
            "N00002", "教育科研部门", "科教人才与科研协同材料", "correct", "tester"
        )
        label_review.save_decision(
            "N00001", "云川市科学技术局", "科技金融与创新扶持材料", "confirm", "tester"
        )
        label_review.batch_decision(
            ["N01001"], "某市政务服务数据管理局", "政务服务与行政通知材料",
            "correct", "tester", source="supplement",
        )
        path = label_review.export_gold()
        wb = load_workbook(path)
        rows = list(wb["金标准"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(rows), 3)
        ids = {row[1] for row in rows}
        self.assertEqual(ids, {"N00001", "N00002", "N01001"})
        coverage = {row[0]: row[3] for row in wb["类别覆盖"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(coverage["公共管理与政务服务材料"], 1)
        wb.close()

    def test_export_gold_to_custom_path(self):
        """训练用金标准可导出到受版本控制的路径，不依赖默认输出目录。"""
        label_review.save_decision(
            "N00001", "云川市科学技术局", "科技金融与创新扶持材料", "confirm", "tester"
        )
        custom = Path(self._tmp.name) / "data" / "gold.xlsx"
        path = label_review.export_gold(custom)
        self.assertEqual(path, custom)
        self.assertTrue(custom.exists())
        wb = load_workbook(custom)
        self.assertEqual(wb["金标准"].max_row, 2)
        wb.close()

    def test_undo(self):
        label_review.save_decision("N00001", "云川市科学技术局",
                                   "科技金融与创新扶持材料", "confirm", "tester")
        self.assertTrue(label_review.delete_decision("N00001"))
        self.assertFalse(label_review.delete_decision("N00001"))
        self.assertEqual(label_review.stats("base")["reviewed"], 0)

    def test_normalize_department(self):
        self.assertEqual(label_review.normalize_department("教育科研部门"), "教育科研部门")
        self.assertEqual(label_review.normalize_department("云川市科学技术局"), "云川市科学技术局")
        self.assertEqual(label_review.normalize_department("本网站将依法处"), "未识别部门")
        self.assertEqual(label_review.normalize_department("", ""), "未识别部门")


class LabelReviewApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-label-api-")
        root = Path(self._tmp.name)
        self.source = root / "标注样本表.xlsx"
        self.supplement = root / "补充样本候选.xlsx"
        _make_base(self.source)
        _make_supplement(self.supplement)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", root / "test.db")
        self.source_patch = mock.patch.object(label_review, "SOURCE_PATH", self.source)
        self.supplement_patch = mock.patch.object(label_review, "SUPPLEMENT_PATH", self.supplement)
        self.export_patch = mock.patch.object(label_review, "EXPORT_DIR", root / "out")
        self.db_patch.start()
        self.source_patch.start()
        self.supplement_patch.start()
        self.export_patch.start()
        label_review.clear_cache()
        self.client = TestClient(app)
        self.client.__enter__()
        self.admin = self._login("admin", "admin123")
        create_user("rev1", "rev123456", "reviewer")
        create_user("op1", "op123456", "operator")
        self.reviewer = self._login("rev1", "rev123456")
        self.operator = self._login("op1", "op123456")

    def _login(self, username: str, password: str) -> dict:
        token = self.client.post(
            "/api/auth/login", json={"username": username, "password": password}
        ).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.source_patch.stop()
        self.supplement_patch.stop()
        self.export_patch.stop()
        label_review.clear_cache()
        self._tmp.cleanup()

    def test_operator_forbidden(self):
        self.assertEqual(self.client.get("/api/label-review/stats", headers=self.operator).status_code, 403)
        self.assertEqual(
            self.client.post("/api/label-review/decision", headers=self.operator,
                             json={"sample_id": "N00001", "action": "skip"}).status_code,
            403,
        )

    def test_reviewer_flow_with_supplement(self):
        stats = self.client.get("/api/label-review/stats?source=supplement", headers=self.reviewer).json()
        self.assertEqual(stats["total"], 2)
        items = self.client.get("/api/label-review/items?source=supplement&limit=2", headers=self.admin).json()
        self.assertEqual(len(items["items"]), 2)
        target = items["items"][0]
        resp = self.client.post(
            "/api/label-review/decision", headers=self.reviewer,
            json={"sample_id": target["sample_id"], "department": target["department"],
                  "category": "政务服务与行政通知材料", "action": "correct",
                  "reason": "抽检", "source": "supplement"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["stats"]["reviewed"], 1)

    def test_batch_endpoint(self):
        resp = self.client.post(
            "/api/label-review/batch", headers=self.reviewer,
            json={"sample_ids": ["N01001", "N01002"],
                  "department": "某市政务服务数据管理局",
                  "category": "政务服务与行政通知材料", "action": "correct",
                  "source": "supplement"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 2)
        export = self.client.get("/api/label-review/export", headers=self.reviewer)
        self.assertEqual(export.status_code, 200)
        self.assertIn("spreadsheetml", export.headers["content-type"])


if __name__ == "__main__":
    unittest.main()


class DepartmentCandidateTest(unittest.TestCase):
    """部门候选过滤：脏值不得作为「真实机关名」被合法化。

    背景：源数据里「要积极布局」这类**正文片段**被误填进了「正确部门」列。
    如果复核界面把它当合法候选展示，人会以为这是可接受的值——等于把噪声固化。
    前端 `departmentOptions` 里的 `looksLikeAgency` 判据必须与后端
    `normalize_department` 的机构名分支一致。
    """

    @staticmethod
    def _looks_like_agency(d: str) -> bool:
        """直接用后端实现（前端是它的镜像），避免测试与实现各写一份而漂移。"""
        from server.label_review import is_agency_name

        return is_agency_name(d)

    def test_accepts_real_agency_names(self):
        for name in ("云川市科学技术局", "云川省政务服务和数据管理局",
                     "市市场监督管理局", "省政务服务和数据管理局"):
            self.assertTrue(self._looks_like_agency(name), name)

    def test_rejects_text_fragments(self):
        """正文片段不是机构名，必须被过滤掉。

        回归：源数据里「要积极布局」「加强科技局」被误填进「正确部门」列，
        它们以「局」结尾、长度也合规——只看后缀+长度会误判为真机构名。
        """
        for frag in ("要积极布局", "加强资源整合", "促进创业和灵活就业发展",
                     "加强科技局", "推进科技局", "推动城乡建设"):
            self.assertFalse(self._looks_like_agency(frag), frag)

    def test_rejects_names_with_punctuation_or_particles(self):
        for bad in ("云川市科学技术局，", "某部门的意见", "我单位高度重视"):
            self.assertFalse(self._looks_like_agency(bad), bad)

    def test_rejects_too_short_and_too_long(self):
        self.assertFalse(self._looks_like_agency("局"))
        self.assertFalse(self._looks_like_agency("云川省云川市科学技术局下属直属单位"))

    def test_backend_and_frontend_agree_on_known_dirty_value(self):
        """实测数据里的真实脏值，修复后应归入角色名或「未识别部门」，不得原样返回。"""
        from server.label_review import normalize_department

        # 回归：曾把「要积极布局」原样当成机构名返回
        self.assertEqual(normalize_department("要积极布局"), "未识别部门")
        # 含角色提示词的落到对应角色，而非丢弃
        self.assertEqual(normalize_department("加强科技局"), "科技部门")

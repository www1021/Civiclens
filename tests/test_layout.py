"""版面分析接入主流程测试（阶段 1.3）。

覆盖三类行为：
1. **纯函数**：区域归属（覆盖率阈值）、类型继承、阅读顺序重排、漏检兜底；
2. **降级**：``.venv-vision`` 不可用 / 子进程失败 / 超时 → ``available=False``，
   调用方保留几何顺序与全 paragraph；
3. **主流程接线**：``_ocr_parse_handler`` 整批一次调用、按版面打类型、表格随版面带回。
"""

from __future__ import annotations

import unittest
from unittest import mock

from city_data_governance.vision import layout as layout_module
from city_data_governance.vision.layout import (
    apply_layout,
    extract_layout_batch,
    geometric_order,
    layout_available,
    order_regions,
)


def _block(block_id, bbox, text="x", btype="paragraph"):
    return {"block_id": block_id, "type": btype, "text": text, "bbox": list(bbox),
            "confidence": 0.99, "reading_order": 0, "source": "ocr"}


def _region(region_id, bbox, rtype, order=0):
    return {"region_id": region_id, "label": rtype, "type": rtype, "score": 0.9,
            "bbox": list(bbox), "reading_order": order}


class GeometricOrderTest(unittest.TestCase):
    def test_same_row_left_to_right(self):
        blocks = [_block("a", [100, 10, 200, 30]), _block("b", [10, 10, 90, 30])]
        self.assertEqual([b["block_id"] for b in geometric_order(blocks)], ["b", "a"])

    def test_rows_top_to_bottom(self):
        blocks = [_block("a", [10, 200, 90, 220]), _block("b", [10, 10, 90, 30])]
        self.assertEqual([b["block_id"] for b in geometric_order(blocks)], ["b", "a"])

    def test_missing_bbox_falls_back_to_reading_order(self):
        blocks = [
            {"block_id": "a", "reading_order": 2},
            {"block_id": "b", "reading_order": 1},
        ]
        self.assertEqual([b["block_id"] for b in geometric_order(blocks)], ["b", "a"])

    def test_empty(self):
        self.assertEqual(geometric_order([]), [])


class ApplyLayoutTest(unittest.TestCase):
    def test_assigns_region_type_and_region_id(self):
        blocks = [_block("l0", [10, 10, 90, 30]), _block("l1", [10, 200, 90, 220])]
        regions = [_region("r1", [0, 0, 200, 100], "header", 1),
                   _region("r2", [0, 150, 200, 400], "paragraph", 2)]
        out, info = apply_layout(blocks, regions)
        by_id = {b["block_id"]: b for b in out}
        self.assertEqual(by_id["l0"]["type"], "header")
        self.assertEqual(by_id["l0"]["region_id"], "r1")
        self.assertEqual(by_id["l1"]["type"], "paragraph")
        self.assertEqual(by_id["l1"]["region_id"], "r2")
        self.assertEqual(info["assigned_ratio"], 1.0)
        self.assertEqual(info["region_count"], 2)

    def test_table_region_blocks_stay_paragraph(self):
        """表格区域的行级文本不标 table：结构由 tables[].cells 单独承载，避免重复消费。"""
        blocks = [_block("l0", [10, 10, 90, 30])]
        out, _ = apply_layout(blocks, [_region("r1", [0, 0, 200, 100], "table", 1)])
        self.assertEqual(out[0]["type"], "paragraph")
        self.assertTrue(out[0]["layout_assigned"])

    def test_reading_order_follows_region_then_geometry(self):
        # 几何序：页眉(100,10) → 正文(10,200) → 标题(10,400)
        # 版面序：标题区(reading_order=1) → 页眉区(2) → 正文区(3)
        blocks = [
            _block("hdr", [100, 10, 190, 30]),
            _block("para", [10, 200, 190, 230]),
            _block("title", [10, 400, 190, 440]),
        ]
        regions = [
            _region("r_title", [0, 380, 200, 460], "title", 1),
            _region("r_hdr", [0, 0, 200, 50], "header", 2),
            _region("r_body", [0, 150, 200, 300], "paragraph", 3),
        ]
        out, _ = apply_layout(blocks, regions)
        self.assertEqual([b["block_id"] for b in out], ["title", "hdr", "para"])
        self.assertEqual([b["reading_order"] for b in out], [1, 2, 3])
        self.assertEqual(out[0]["type"], "title")

    def test_blocks_below_coverage_stay_and_are_kept(self):
        """版面漏检（覆盖率 < 0.5）时块不丢，按几何位置插回。"""
        blocks = [_block("l0", [10, 10, 90, 30]), _block("stray", [10, 500, 90, 520])]
        regions = [_region("r1", [0, 0, 200, 100], "header", 1)]
        out, info = apply_layout(blocks, regions)
        self.assertEqual(len(out), 2)
        stray = next(b for b in out if b["block_id"] == "stray")
        self.assertEqual(stray["type"], "paragraph")
        self.assertFalse(stray["layout_assigned"])
        self.assertNotIn("region_id", stray)
        self.assertEqual(info["assigned_blocks"], 1)

    def test_no_regions_falls_back_to_geometric(self):
        blocks = [_block("a", [100, 10, 200, 30]), _block("b", [10, 10, 90, 30])]
        out, info = apply_layout(blocks, [])
        self.assertEqual([b["block_id"] for b in out], ["b", "a"])
        self.assertEqual([b["reading_order"] for b in out], [1, 2])
        self.assertEqual(info["region_count"], 0)
        self.assertTrue(all(not b["layout_assigned"] for b in out))

    def test_invalid_region_bbox_ignored(self):
        blocks = [_block("a", [10, 10, 90, 30])]
        out, info = apply_layout(blocks, [_region("bad", [0, 0, 0, 0], "title", 1)])
        self.assertEqual(info["region_count"], 0)
        self.assertEqual(out[0]["reading_order"], 1)

    def test_empty_blocks(self):
        out, info = apply_layout([], [_region("r1", [0, 0, 10, 10], "title", 1)])
        self.assertEqual(out, [])
        self.assertEqual(info["assigned_ratio"], 0.0)

    def test_does_not_mutate_input(self):
        blocks = [_block("a", [10, 10, 90, 30])]
        apply_layout(blocks, [_region("r1", [0, 0, 200, 100], "title", 1)])
        self.assertEqual(blocks[0]["type"], "paragraph")
        self.assertEqual(blocks[0]["reading_order"], 0)

    def test_tall_table_region_does_not_swallow_far_paragraph(self):
        """回归：高表格框不能像「文字行几何序」那样把远处段落吞进同一行。

        真实表格页（02_table_gdgb22_p29_1）实测：表格框 y 657~1959、页脚段
        y 2047~2069，行高 0.6 判据会让二者被判为同一「行」→ 页脚排到表格前，
        逆序 +48。区域必须按顶边排。
        """
        blocks = [
            _block("in_tbl", [300.0, 683.0, 450.0, 720.0]),      # 表格内首行
            _block("foot", [223.0, 2042.0, 360.0, 2077.0]),       # 页脚（表格下方）
        ]
        regions = [
            _region("r_tbl", [218.0, 656.0, 1433.0, 1958.0], "table", 0),
            _region("r_foot", [225.0, 2046.0, 357.0, 2070.0], "paragraph", 0),
        ]
        out, _ = apply_layout(blocks, regions)
        self.assertEqual([b["block_id"] for b in out], ["in_tbl", "foot"])
        self.assertEqual([b["reading_order"] for b in out], [1, 2])

    def test_side_by_side_regions_order_left_to_right(self):
        """顶边相近的并排文字区域（左栏 / 右栏）按横向位置排。"""
        blocks = [_block("right", [700.0, 100.0, 900.0, 130.0]),
                  _block("left", [100.0, 102.0, 300.0, 132.0])]
        regions = [
            _region("r_right", [700.0, 100.0, 900.0, 130.0], "paragraph", 0),
            _region("r_left", [100.0, 102.0, 300.0, 132.0], "paragraph", 0),
        ]
        out, _ = apply_layout(blocks, regions)
        self.assertEqual([b["block_id"] for b in out], ["left", "right"])

    def test_non_text_region_blocks_not_lost(self):
        """印章/图片区域的块走几何通道：保留归属与顺序，一个都不能丢。"""
        blocks = [
            _block("head", [300.0, 100.0, 900.0, 130.0]),
            _block("seal", [280.0, 400.0, 600.0, 520.0]),
            _block("tail", [300.0, 600.0, 900.0, 630.0]),
        ]
        regions = [
            _region("r_head", [280.0, 90.0, 920.0, 140.0], "paragraph", 0),
            _region("r_seal", [260.0, 380.0, 620.0, 540.0], "stamp_candidate", 0),
            _region("r_tail", [280.0, 590.0, 920.0, 640.0], "paragraph", 0),
        ]
        out, info = apply_layout(blocks, regions)
        self.assertEqual(len(out), 3, "块丢失")
        self.assertEqual([b["block_id"] for b in out], ["head", "seal", "tail"])
        self.assertEqual([b["reading_order"] for b in out], [1, 2, 3])
        seal = next(b for b in out if b["block_id"] == "seal")
        self.assertEqual(seal["region_id"], "r_seal")
        self.assertEqual(info["assigned_ratio"], 1.0)
        for b in out:
            self.assertNotIn("_region_order", b, "内部字段泄漏到结果")

    def test_explicit_reading_order_is_respected(self):
        """外部给了正整数 reading_order 就采信它（未来换栏感知模型时不用改主环境）。"""
        blocks = [_block("a", [10.0, 400.0, 90.0, 430.0]), _block("b", [10.0, 10.0, 90.0, 40.0])]
        regions = [
            _region("r_low", [0.0, 380.0, 200.0, 460.0], "title", 1),
            _region("r_high", [0.0, 0.0, 200.0, 50.0], "header", 2),
        ]
        out, _ = apply_layout(blocks, regions)
        self.assertEqual([b["block_id"] for b in out], ["a", "b"])

    def test_region_score_attached_as_separate_field(self):
        """区域检测分数落在 layout_confidence，绝不能覆盖 OCR 的 confidence。"""
        blocks = [_block("l0", [10, 10, 90, 30])]
        blocks[0]["confidence"] = 0.77
        out, info = apply_layout(blocks, [_region("r1", [0, 0, 200, 100], "paragraph", 1)])
        self.assertEqual(out[0]["confidence"], 0.77)
        self.assertEqual(out[0]["layout_confidence"], 0.9)
        self.assertEqual(info["region_confidence_mean"], 0.9)
        self.assertEqual(info["region_confidence_min"], 0.9)
        self.assertEqual(info["region_confidence_count"], 1)

    def test_unassigned_block_has_no_layout_confidence(self):
        blocks = [_block("stray", [10, 500, 90, 520])]
        out, _ = apply_layout(blocks, [_region("r1", [0, 0, 200, 100], "header", 1)])
        self.assertNotIn("layout_confidence", out[0])

    def test_region_summary_ignores_missing_or_invalid_scores(self):
        regions = [
            _region("r1", [0, 0, 100, 50], "title", 1),
            {**_region("r2", [0, 100, 100, 150], "paragraph", 2), "score": None},
            {**_region("r3", [0, 200, 100, 250], "paragraph", 3), "score": "bad"},
        ]
        _, info = apply_layout([_block("b", [10, 10, 90, 30])], regions)
        self.assertEqual(info["region_confidence_count"], 1)

    def test_order_regions_is_public_ordering_judge(self):
        regions = [
            _region("footer", [0, 900, 200, 950], "footer"),
            _region("header", [0, 0, 200, 50], "header"),
            _region("table", [0, 100, 200, 800], "table"),
        ]
        out = order_regions(regions)
        self.assertEqual([r["region_id"] for r in out], ["header", "table", "footer"])
        self.assertEqual([r["reading_order"] for r in out], [1, 2, 3])


class ExtractLayoutBatchTest(unittest.TestCase):
    def test_layout_available_returns_bool(self):
        self.assertIsInstance(layout_available(), bool)

    def test_degrades_when_env_unavailable(self):
        with mock.patch.object(layout_module, "layout_available", return_value=False):
            result = extract_layout_batch([{"key": "0", "image": "x.png"}])
        self.assertFalse(result["available"])
        self.assertEqual(result["error"], "vision_env_unavailable")

    def test_empty_pages_short_circuits(self):
        result = extract_layout_batch([])
        self.assertTrue(result["available"])
        self.assertEqual(result["pages"], {})

    def test_subprocess_failure_degrades(self):
        with mock.patch.object(layout_module, "layout_available", return_value=True), \
                mock.patch.object(layout_module.subprocess, "run",
                                  return_value=mock.Mock(returncode=1, stdout="", stderr="")):
            result = extract_layout_batch([{"key": "0", "image": "x.png"}])
        self.assertFalse(result["available"])
        self.assertEqual(result["error"], "subprocess_failed")

    def test_timeout_degrades(self):
        import subprocess as sp
        with mock.patch.object(layout_module, "layout_available", return_value=True), \
                mock.patch.object(layout_module.subprocess, "run",
                                  side_effect=sp.TimeoutExpired(cmd="x", timeout=1)):
            result = extract_layout_batch([{"key": "0", "image": "x.png"}])
        self.assertFalse(result["available"])
        self.assertEqual(result["error"], "timeout")

    def test_parses_subprocess_payload(self):
        payload = {
            "available": True,
            "model_name": "PP-DocLayout-M",
            "timing": {"total_s": 9.5},
            "pages": {"0": {"regions": [{"type": "title"}], "tables": [], "error": ""}},
        }

        def fake_run(cmd, **kwargs):
            out_path = cmd[cmd.index("--out") + 1]
            import json
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(layout_module, "layout_available", return_value=True), \
                mock.patch.object(layout_module.subprocess, "run", side_effect=fake_run):
            result = extract_layout_batch([{"key": "0", "image": "x.png"}])
        self.assertTrue(result["available"])
        self.assertEqual(result["model_name"], "PP-DocLayout-M")
        self.assertEqual(result["pages"]["0"]["regions"][0]["type"], "title")


class HandlerLayoutWiringTest(unittest.TestCase):
    """主流程接线：整批一次调用 + 版面套用 + 表格带回。"""

    def setUp(self):
        import server.app as app_module
        self.app_module = app_module

    def _ocr_result(self, text="内容"):
        blocks = [{"block_id": "l0", "type": "paragraph", "text": text,
                   "bbox": [10.0, 10.0, 190.0, 30.0], "confidence": 0.95,
                   "low_confidence": False, "reading_order": 1, "source": "ocr"}]
        return {"available": True, "block_count": 1, "full_text": text, "blocks": blocks,
                "low_confidence_count": 0, "low_confidence_ratio": 0.0,
                "mean_confidence": 0.95, "error": ""}

    def _prep(self, path):
        return {"ocr_path": str(path), "width": 200, "height": 300, "used": "original",
                "reason": "no_operations",
                "preprocess": {"mode": "auto", "available": True, "applied": False,
                               "operations": [], "quality": {}, "warnings": [],
                               "document_detected": True, "rotation_applied_deg": 0,
                               "original_image": "", "processed_image": "", "used": "original",
                               "reason": "no_operations"}}

    def _batch(self, available=True, regions=None, tables=None, error=""):
        return {"available": available, "model_name": "PP-DocLayout-M" if available else "",
                "timing": {}, "error": error,
                "pages": {"0": {"regions": regions or [], "tables": tables or [],
                                "error": "", "timing": {}}}}

    def test_batch_called_once_for_multiple_pages(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = []
            for i in range(3):
                p = root / f"scan{i}.png"
                p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
                paths.append(str(p))
            with mock.patch.object(self.app_module, "ocr_image", side_effect=self._ocr_result), \
                    mock.patch.object(self.app_module, "prepare_ocr_input",
                                      side_effect=lambda path, root_: self._prep(path)), \
                    mock.patch.object(self.app_module, "layout_available", return_value=True), \
                    mock.patch.object(self.app_module, "extract_layout_batch",
                                      return_value=self._batch()) as batch_mock:
                result = self.app_module._ocr_parse_handler(
                    {"paths": paths, "upload_root": tmp}, lambda a, b, stage="": None)
        self.assertEqual(batch_mock.call_count, 1)
        self.assertEqual(len(batch_mock.call_args[0][0]), 3)
        self.assertEqual(len(result["files"]), 3)

    def test_layout_regions_applied_to_blocks(self):
        import tempfile
        from pathlib import Path
        regions = [{"region_id": "r1", "type": "title", "score": 0.9,
                    "bbox": [0.0, 0.0, 200.0, 60.0], "reading_order": 1}]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            with mock.patch.object(self.app_module, "ocr_image", side_effect=self._ocr_result), \
                    mock.patch.object(self.app_module, "prepare_ocr_input",
                                      side_effect=lambda path, root_: self._prep(path)), \
                    mock.patch.object(self.app_module, "layout_available", return_value=True), \
                    mock.patch.object(self.app_module, "extract_layout_batch",
                                      return_value=self._batch(regions=regions)):
                result = self.app_module._ocr_parse_handler(
                    {"paths": [str(p)], "upload_root": tmp}, lambda a, b, stage="": None)
        entry = result["files"][0]
        self.assertEqual(entry["blocks"][0]["type"], "title")
        self.assertTrue(entry["layout"]["available"])
        self.assertEqual(entry["layout"]["model_name"], "PP-DocLayout-M")
        self.assertEqual(entry["layout"]["assigned_ratio"], 1.0)

    def test_tables_come_from_batch(self):
        import tempfile
        from pathlib import Path
        tables = [{"bbox": [0, 0, 10, 10], "rows": 2, "cols": 2, "html": "<table></table>",
                   "cells": [], "structure_score": 0.9, "consistent": True,
                   "rows_consistent": True}]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            with mock.patch.object(self.app_module, "ocr_image", side_effect=self._ocr_result), \
                    mock.patch.object(self.app_module, "prepare_ocr_input",
                                      side_effect=lambda path, root_: self._prep(path)), \
                    mock.patch.object(self.app_module, "layout_available", return_value=True), \
                    mock.patch.object(self.app_module, "extract_layout_batch",
                                      return_value=self._batch(tables=tables)):
                result = self.app_module._ocr_parse_handler(
                    {"paths": [str(p)], "upload_root": tmp}, lambda a, b, stage="": None)
        self.assertEqual(len(result["files"][0]["tables"]), 1)

    def test_degrades_to_paragraph_when_batch_unavailable(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            with mock.patch.object(self.app_module, "ocr_image", side_effect=self._ocr_result), \
                    mock.patch.object(self.app_module, "prepare_ocr_input",
                                      side_effect=lambda path, root_: self._prep(path)), \
                    mock.patch.object(self.app_module, "layout_available", return_value=True), \
                    mock.patch.object(self.app_module, "extract_layout_batch",
                                      return_value=self._batch(available=False,
                                                               error="vision_env_unavailable")):
                result = self.app_module._ocr_parse_handler(
                    {"paths": [str(p)], "upload_root": tmp}, lambda a, b, stage="": None)
        entry = result["files"][0]
        self.assertEqual(entry["blocks"][0]["type"], "paragraph")
        self.assertFalse(entry["layout"]["available"])
        self.assertEqual(entry["tables"], [])
        self.assertEqual(entry["table_error"], "vision_env_unavailable")
        self.assertFalse(result["layout"]["available"])


if __name__ == "__main__":
    unittest.main()
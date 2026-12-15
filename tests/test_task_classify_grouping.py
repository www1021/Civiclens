"""OCR 任务分类的文档级聚合：PDF 各页必须拼回同一份文档。"""

from __future__ import annotations

import unittest

from server.app import _group_task_files


def _page(number: int, text: str, *, confidence: float = 1.0, table: bool = False) -> dict:
    return {
        "filename": f"通知_第{number}页.png",
        "source_filename": "通知.pdf",
        "page_number": number,
        "page_count": 2,
        "full_text": text,
        "blocks": [{
            "block_id": f"p{number}_l1",
            "text": text,
            "confidence": confidence,
            "bbox": [0, 0, 10, 10],
        }],
        "tables": [{"rows": 1}] if table else [],
    }


class GroupTaskFilesTest(unittest.TestCase):
    def test_pdf_pages_become_one_document_in_page_order(self):
        files = [
            _page(2, "第二页正文"),
            _page(1, "第一页正文", confidence=0.5, table=True),
        ]
        documents = _group_task_files(files, {})

        self.assertEqual(len(documents), 1)
        doc = documents[0]
        self.assertEqual(doc["filename"], "通知.pdf")
        self.assertEqual(doc["title"], "通知")
        self.assertEqual(doc["file_type"], "pdf")
        self.assertEqual(doc["content"], "第一页正文\n第二页正文")
        self.assertEqual(doc["ocr"]["page_count"], 2)
        self.assertEqual(doc["ocr"]["has_table"], 1)
        self.assertEqual(doc["ocr"]["low_confidence_count"], 1)
        self.assertLess(doc["ocr"]["mean_confidence"], 1.0)

    def test_corrections_are_applied_before_aggregation(self):
        files = [_page(1, "原文")]
        documents = _group_task_files(
            files, {("通知_第1页.png", "p1_l1"): "人工修正文本"}
        )
        self.assertEqual(documents[0]["content"], "人工修正文本")

    def test_images_stay_separate_documents(self):
        files = [
            {"filename": "扫描A.png", "source_filename": "扫描A.png",
             "blocks": [{"block_id": "l1", "text": "甲", "confidence": 1.0}], "tables": []},
            {"filename": "扫描B.png", "source_filename": "扫描B.png",
             "blocks": [{"block_id": "l1", "text": "乙", "confidence": 1.0}], "tables": []},
        ]
        documents = _group_task_files(files, {})
        self.assertEqual([d["filename"] for d in documents], ["扫描A.png", "扫描B.png"])
        self.assertEqual([d["file_type"] for d in documents], ["png", "png"])

    def test_page_without_blocks_uses_full_text(self):
        files = [{
            "filename": "空白页_第1页.png", "source_filename": "空白页.pdf",
            "page_number": 1, "page_count": 1, "blocks": [], "full_text": "已提取文本",
            "tables": [],
        }]
        documents = _group_task_files(files, {})
        self.assertEqual(documents[0]["content"], "已提取文本")


if __name__ == "__main__":
    unittest.main()

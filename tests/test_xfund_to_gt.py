from __future__ import annotations

import unittest

from scripts.xfund_to_gt import _block_text, _union_bbox, convert


class XfundToGtTest(unittest.TestCase):
    def test_union_bbox(self):
        self.assertEqual(_union_bbox([{"box": [10, 20, 30, 40]}, {"box": [5, 25, 15, 50]}]),
                         [5.0, 20.0, 30.0, 50.0])
        self.assertEqual(_union_bbox([]), [0.0, 0.0, 0.0, 0.0])

    def test_block_text_prefers_text_then_words(self):
        self.assertEqual(_block_text({"text": "标题", "words": [{"text": "x"}]}), "标题")
        self.assertEqual(_block_text({"words": [{"text": "甲"}, {"text": "乙"}]}), "甲乙")

    def test_kv_extraction_and_shape(self):
        data = {"documents": [{"img": {"fname": "a/b.jpg", "width": 100, "height": 200}, "document": [
            {"id": 0, "label": "question", "text": "姓名", "words": [{"text": "姓名", "box": [1, 2, 3, 4]}], "linking": [[0, 1]]},
            {"id": 1, "label": "answer", "text": "张三", "words": [{"text": "张三", "box": [5, 6, 7, 8]}], "linking": []},
        ]}]}
        manifest = convert(data)
        self.assertEqual(len(manifest["pages"]), 1)
        page = manifest["pages"][0]
        self.assertEqual(page["image_file"], "b.jpg")  # basename only
        self.assertEqual(page["business_fields"], {"姓名": {"value": "张三", "bbox": [5.0, 6.0, 7.0, 8.0]}})
        self.assertEqual(len(page["blocks"]), 2)
        self.assertEqual(page["blocks"][0]["xfund_label"], "question")
        self.assertEqual(page["blocks"][0]["bbox"], [1.0, 2.0, 3.0, 4.0])

    def test_rejects_wrong_shape(self):
        with self.assertRaises(ValueError):
            convert([])


if __name__ == "__main__":
    unittest.main()

"""上传文件名解码测试（2026-11-13）。

旧实现把浏览器传来的 percent-encoded 文件名直接交给 ``sanitize_path_part``，
80 字符截断会切在半个 UTF-8 编码中间，落盘名与界面 49 页标题全变成
``%28C063%29...%E5%86%.pdf`` 这种永远解不开的乱码。
"""

from __future__ import annotations

import unittest

from city_data_governance.exporter import sanitize_path_part
from server.app import _display_upload_name

ENCODED = (
    "%28C063%29%E5%9F%BA%E4%BA%8E%E4%BC%98%E5%8C%96%E7%AE%97%E6%B3%95"
    "%E7%9A%84%E7%A0%94%E7%A9%B6%E6%8A%A5%E5%91%8A.pdf"
)


class UploadFilenameTest(unittest.TestCase):
    def test_percent_encoded_chinese_name_is_restored(self):
        self.assertEqual(_display_upload_name(ENCODED), "(C063)基于优化算法的研究报告.pdf")

    def test_plain_name_is_untouched(self):
        self.assertEqual(_display_upload_name("计算机网络实验报告.docx"), "计算机网络实验报告.docx")

    def test_double_encoded_name_is_restored(self):
        self.assertEqual(_display_upload_name("%2528C063%2529.pdf"), "(C063).pdf")

    def test_decode_happens_before_truncation(self):
        # 长中文名被截断也不该留下 %XX 残片；扩展名必须保留。
        long_name = "关于" + "城市治理材料归档与复核" * 12 + ".pdf"
        encoded = "".join(f"%{b:02X}" for b in long_name.encode("utf-8"))
        decoded = _display_upload_name(encoded)
        cleaned = sanitize_path_part(decoded, keep_ext=True)
        self.assertEqual(decoded, long_name)
        self.assertTrue(cleaned.endswith(".pdf"))
        self.assertNotIn("%", cleaned)

    def test_empty_or_invalid_input_keeps_a_usable_name(self):
        self.assertEqual(_display_upload_name(""), "")
        self.assertEqual(_display_upload_name("%ZZ-not-hex.pdf"), "%ZZ-not-hex.pdf")


if __name__ == "__main__":
    unittest.main()

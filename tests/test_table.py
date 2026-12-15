"""表格结构识别主流程封装测试：可用性检测 + 环境缺失时优雅降级。"""

from __future__ import annotations

import unittest
from unittest import mock

from city_data_governance.vision import table as table_module


class TableSubprocessTest(unittest.TestCase):
    def test_table_available_returns_bool(self):
        self.assertIsInstance(table_module.table_available(), bool)

    def test_extract_tables_degrades_when_env_unavailable(self):
        with mock.patch.object(table_module, "table_available", return_value=False):
            result = table_module.extract_tables("whatever.png")
        self.assertFalse(result["available"])
        self.assertEqual(result["tables"], [])
        self.assertEqual(result["error"], "vision_env_unavailable")


if __name__ == "__main__":
    unittest.main()

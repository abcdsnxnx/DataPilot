# ================================================================
# DataPilot Phase 2 Schema Tool Tests
# Description: 验证 SQLite 元数据读取、隐藏表过滤和 LangChain 工具适配。
# ================================================================

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from langchain.tools import BaseTool

from datapilot.tools.config import DEFAULT_CONFIG, DEFAULT_DATABASE_PATH
from datapilot.tools.schema_tool import (
    get_database_schema,
    get_database_schema_tool,
)


class TestSchemaTool(unittest.TestCase):
    """验证 get_database_schema 的结构、安全过滤和工具接口。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "schema_audit.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def test_01_database_exists(self) -> None:
        """演示数据库必须由第一阶段初始化完成。"""
        self.assertTrue(DEFAULT_DATABASE_PATH.is_file())

    def test_02_schema_returns_only_public_tables(self) -> None:
        """Schema 必须读取真实元数据，并隐藏内部表与 SQLite 系统表。"""
        result = get_database_schema(config=self.config)

        self.assertTrue(result["success"])
        table_names = {table["name"] for table in result["tables"]}
        self.assertEqual(
            table_names,
            {
                "dim_date",
                "dim_product_category",
                "dim_product",
                "dim_region",
                "dim_customer",
                "fact_sales_order",
                "fact_sales_item",
            },
        )
        self.assertNotIn("sys_user", table_names)
        self.assertNotIn("task_execution_log", table_names)
        self.assertFalse(any(name.startswith("sqlite_") for name in table_names))

    def test_03_columns_primary_keys_and_foreign_keys(self) -> None:
        """字段类型、主键与外键应来自 SQLite PRAGMA 元数据。"""
        result = get_database_schema(config=self.config)
        tables = {table["name"]: table for table in result["tables"]}

        order_table = tables["fact_sales_order"]
        order_columns = {column["name"]: column for column in order_table["columns"]}
        self.assertTrue(order_columns["order_id"]["primary_key"])
        self.assertEqual(order_columns["total_amount"]["type"], "DECIMAL(12, 2)")

        item_table = tables["fact_sales_item"]
        item_foreign_keys = {
            (foreign_key["from_column"], foreign_key["to_table"], foreign_key["to_column"])
            for foreign_key in item_table["foreign_keys"]
        }
        self.assertIn(
            ("order_id", "fact_sales_order", "order_id"),
            item_foreign_keys,
        )
        self.assertIn(
            ("product_id", "dim_product", "product_id"),
            item_foreign_keys,
        )

    def test_04_text_output_is_llm_friendly_and_filtered(self) -> None:
        """文本 Schema 应包含公开表字段，且不泄露隐藏表。"""
        result = get_database_schema(output_format="text", config=self.config)

        self.assertTrue(result["success"])
        self.assertIn("表 fact_sales_order:", result["text"])
        self.assertIn("order_id INTEGER [PK]", result["text"])
        self.assertIn("order_id -> fact_sales_order.order_id", result["text"])
        self.assertNotIn("sys_user", result["text"])
        self.assertNotIn("task_execution_log", result["text"])

    def test_05_langchain_tool_exposes_only_safe_arguments(self) -> None:
        """LangChain Tool 不应允许调用者传入 db_path 或 allowed_tables。"""
        self.assertIsInstance(get_database_schema_tool, BaseTool)
        self.assertEqual(get_database_schema_tool.name, "get_database_schema")
        self.assertEqual(set(get_database_schema_tool.args.keys()), {"output_format"})
        self.assertNotIn("db_path", get_database_schema_tool.args)
        self.assertNotIn("allowed_tables", get_database_schema_tool.args)

        with patch(
            "datapilot.tools.schema_tool.get_config",
            return_value=self.config,
        ):
            raw_result = get_database_schema_tool.invoke({"output_format": "json"})

        parsed = json.loads(raw_result)
        self.assertTrue(parsed["success"])
        self.assertEqual(len(parsed["tables"]), 7)

    def test_06_invalid_format_returns_structured_error(self) -> None:
        """非法输出格式返回结构化错误，而不是抛出未处理异常。"""
        result = get_database_schema(output_format="xml", config=self.config)
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()


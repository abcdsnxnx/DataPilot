# ================================================================
# DataPilot Phase 2 SQL Validator Tests
# Description: 验证 SQLGlot AST 只读校验、表字段作用域和绕过防护。
# ================================================================

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from datapilot.tools.config import DEFAULT_CONFIG
from datapilot.tools.sql_validator import validate_sql, validate_sql_tool


class TestSQLValidatorNormalQueries(unittest.TestCase):
    """正常只读分析 SQL 应通过 AST 校验。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "validator_normal.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def test_01_normal_queries(self) -> None:
        """覆盖商品列表、区域汇总、月度趋势、排名、JOIN、CTE 和子查询。"""
        queries = {
            "product_list": (
                "SELECT product_id, product_name, unit_price "
                "FROM dim_product ORDER BY product_id LIMIT 5",
                {"dim_product"},
            ),
            "region_sales": (
                "SELECT r.region_name, ROUND(SUM(i.line_total), 2) AS sales_amount "
                "FROM fact_sales_item i "
                "JOIN fact_sales_order o ON i.order_id = o.order_id "
                "JOIN dim_region r ON o.region_id = r.region_id "
                "GROUP BY r.region_id, r.region_name "
                "ORDER BY sales_amount DESC",
                {"fact_sales_item", "fact_sales_order", "dim_region"},
            ),
            "monthly_trend": (
                "SELECT strftime('%Y-%m', d.full_date) AS month, "
                "ROUND(SUM(i.line_total), 2) AS sales_amount "
                "FROM fact_sales_item i "
                "JOIN fact_sales_order o ON i.order_id = o.order_id "
                "JOIN dim_date d ON o.order_date_id = d.date_id "
                "GROUP BY strftime('%Y-%m', d.full_date) ORDER BY month",
                {"fact_sales_item", "fact_sales_order", "dim_date"},
            ),
            "product_ranking": (
                "SELECT p.product_name, SUM(i.quantity) AS total_quantity "
                "FROM fact_sales_item i JOIN dim_product p ON i.product_id = p.product_id "
                "GROUP BY p.product_id, p.product_name "
                "ORDER BY total_quantity DESC LIMIT 10",
                {"fact_sales_item", "dim_product"},
            ),
            "multi_join": (
                "SELECT c.customer_name, r.region_name, o.total_amount "
                "FROM fact_sales_order o "
                "JOIN dim_customer c ON o.customer_id = c.customer_id "
                "JOIN dim_region r ON o.region_id = r.region_id LIMIT 10",
                {"fact_sales_order", "dim_customer", "dim_region"},
            ),
            "cte": (
                "WITH monthly AS ("
                "SELECT o.order_date_id, SUM(i.line_total) AS amount "
                "FROM fact_sales_item i JOIN fact_sales_order o ON i.order_id = o.order_id "
                "GROUP BY o.order_date_id"
                ") SELECT SUM(amount) AS total_amount FROM monthly",
                {"fact_sales_item", "fact_sales_order"},
            ),
            "nested_subquery": (
                "SELECT product_name FROM dim_product WHERE product_id IN ("
                "SELECT product_id FROM fact_sales_item WHERE quantity > 5"
                ") LIMIT 5",
                {"dim_product", "fact_sales_item"},
            ),
            "table_alias": (
                "SELECT p.product_name, c.category_name "
                "FROM dim_product AS p "
                "JOIN dim_product_category AS c ON p.category_id = c.category_id "
                "LIMIT 5",
                {"dim_product", "dim_product_category"},
            ),
            "uppercase_identifiers": (
                "SELECT PRODUCT_NAME FROM DIM_PRODUCT LIMIT 1",
                {"dim_product"},
            ),
            "trailing_comment": (
                "SELECT product_name FROM dim_product; -- trailing comment",
                {"dim_product"},
            ),
        }

        for name, (sql, expected_tables) in queries.items():
            with self.subTest(name=name):
                result = validate_sql(sql, config=self.config)
                self.assertTrue(result["success"], result)
                self.assertEqual(result["statement_type"], "SELECT")
                self.assertTrue(expected_tables.issubset(set(result["tables"])))
                self.assertIsNotNone(result["normalized_sql"])

    def test_02_langchain_tool_adapter(self) -> None:
        """LangChain Tool 适配层应返回可解析的 JSON。"""
        with patch(
            "datapilot.tools.sql_validator.get_config",
            return_value=self.config,
        ):
            raw_result = validate_sql_tool.invoke(
                {"sql": "SELECT product_id FROM dim_product LIMIT 1"}
            )

        result = json.loads(raw_result)
        self.assertTrue(result["success"])
        self.assertEqual(set(validate_sql_tool.args.keys()), {"sql"})


class TestSQLValidatorSecurity(unittest.TestCase):
    """危险 SQL、绕过方式与内部表访问必须被拒绝。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "validator_security.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def test_01_reject_dml_ddl_and_attach(self) -> None:
        """拒绝 DELETE/UPDATE/INSERT/DROP/ATTACH 等非只读语句。"""
        cases = {
            "delete": "DELETE FROM dim_product",
            "update": "UPDATE dim_product SET unit_price = 0",
            "insert": "INSERT INTO dim_region (region_id, region_name) VALUES (99, 'X')",
            "drop": "DROP TABLE dim_product",
            "alter": "ALTER TABLE dim_product ADD COLUMN extra TEXT",
            "create": "CREATE TABLE x (id INTEGER)",
            "attach": "ATTACH DATABASE 'other.db' AS other",
            "detach": "DETACH DATABASE other",
            "pragma": "PRAGMA table_info(dim_product)",
            "vacuum": "VACUUM",
            "transaction": "BEGIN TRANSACTION",
        }

        for name, sql in cases.items():
            with self.subTest(name=name):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])
                self.assertIn(
                    result["error_type"],
                    {
                        "UNSUPPORTED_STATEMENT",
                        "DANGEROUS_STATEMENT",
                        "SQL_SYNTAX_ERROR",
                        "SQL_PARSE_ERROR",
                    },
                )

    def test_02_reject_multiple_statements_and_comment_bypass(self) -> None:
        """分号、注释和嵌套多语句均不能绕过单语句限制。"""
        cases = [
            "SELECT * FROM dim_product; SELECT * FROM dim_region",
            "SELECT * FROM dim_product; DROP TABLE dim_product",
            "SELECT * FROM dim_product -- comment\n; DROP TABLE dim_product",
            "/* leading */ SELECT * FROM dim_product; DELETE FROM dim_product",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_type"], "MULTIPLE_STATEMENTS")

    def test_03_reject_unauthorized_and_unknown_tables(self) -> None:
        """内部表、SQLite 元数据表和未知表都不能访问。"""
        cases = {
            "sys_user": ("SELECT username FROM sys_user", "UNAUTHORIZED_TABLE"),
            "task_execution_log": (
                "SELECT sql_query FROM task_execution_log",
                "UNAUTHORIZED_TABLE",
            ),
            "sqlite_master": (
                "SELECT name FROM sqlite_master",
                "UNAUTHORIZED_TABLE",
            ),
            "unknown": ("SELECT * FROM not_a_real_table", "UNKNOWN_TABLE"),
            "temp_schema": (
                "SELECT * FROM temp.dim_product",
                "UNAUTHORIZED_TABLE",
            ),
        }
        for name, (sql, expected_error) in cases.items():
            with self.subTest(name=name):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_type"], expected_error)

    def test_04_reject_unknown_columns_in_alias_cte_and_subquery(self) -> None:
        """字段作用域校验必须覆盖别名、CTE 与子查询。"""
        cases = [
            "SELECT missing_column FROM dim_product",
            "SELECT p.missing_column FROM dim_product p",
            "WITH x AS (SELECT product_id FROM dim_product) SELECT missing_column FROM x",
            "SELECT * FROM (SELECT missing_column FROM dim_product) q",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_type"], "UNKNOWN_COLUMN")

    def test_05_reject_malicious_cte_and_nested_internal_table_access(self) -> None:
        """CTE 或子查询中访问内部表、嵌套写操作必须拒绝。"""
        cases = [
            "WITH x AS (SELECT * FROM sys_user) SELECT * FROM x",
            "SELECT * FROM (SELECT username FROM sys_user) q",
            "SELECT * FROM dim_product WHERE product_id IN "
            "(SELECT user_id FROM sys_user)",
            "WITH x AS (DELETE FROM dim_product RETURNING *) SELECT * FROM x",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])

    def test_06_reject_dangerous_functions(self) -> None:
        """文件、扩展加载和动态执行函数在 AST 层被拒绝。"""
        cases = [
            "SELECT load_extension('extension')",
            "SELECT readfile('/etc/passwd')",
            "SELECT writefile('target.txt', 'content')",
            "SELECT fts3_tokenizer('simple')",
            "SELECT eval('1 + 1')",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                result = validate_sql(sql, config=self.config)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_type"], "DANGEROUS_FUNCTION")

    def test_07_reject_empty_syntax_error_and_too_long_sql(self) -> None:
        """空输入、语法错误和超长 SQL 均返回结构化错误。"""
        empty = validate_sql("   -- only comment", config=self.config)
        self.assertEqual(empty["error_type"], "EMPTY_SQL")

        syntax = validate_sql("SELECT FROM dim_product", config=self.config)
        self.assertFalse(syntax["success"])
        self.assertIn(
            syntax["error_type"],
            {"SQL_SYNTAX_ERROR", "SQL_PARSE_ERROR"},
        )

        too_long = validate_sql(
            "SELECT " + "1 + " * (self.config.max_sql_length // 4) + "1",
            config=self.config,
        )
        self.assertFalse(too_long["success"])
        self.assertEqual(too_long["error_type"], "SQL_TOO_LONG")


if __name__ == "__main__":
    unittest.main()


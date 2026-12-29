# ================================================================
# DataPilot Phase 2 Read-only Query Tool Tests
# Description: 验证只读执行、结果限制、超时、审计和底层 authorizer。
# ================================================================

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from datapilot.tools.config import DEFAULT_CONFIG, DEFAULT_DATABASE_PATH
from datapilot.tools.query_tool import (
    _build_authorizer,
    execute_readonly_sql,
    execute_readonly_sql_tool,
)


def _sha256(path: Path) -> str:
    """计算文件哈希，用于验证只读查询没有修改数据库文件。"""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class TestQueryToolNormalAndLimits(unittest.TestCase):
    """验证正常查询、结果限制和结构化错误。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "query_normal.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def test_01_required_normal_queries(self) -> None:
        """执行商品、区域、月度、排行、JOIN、聚合、CTE、子查询和别名查询。"""
        queries = {
            "product_list": (
                "SELECT product_id, product_name, unit_price "
                "FROM dim_product ORDER BY product_id LIMIT 5",
                5,
            ),
            "region_sales": (
                "SELECT r.region_name, ROUND(SUM(i.line_total), 2) AS sales_amount "
                "FROM fact_sales_item i "
                "JOIN fact_sales_order o ON i.order_id = o.order_id "
                "JOIN dim_region r ON o.region_id = r.region_id "
                "GROUP BY r.region_id, r.region_name ORDER BY sales_amount DESC",
                5,
            ),
            "monthly_trend": (
                "SELECT strftime('%Y-%m', d.full_date) AS month, "
                "ROUND(SUM(i.line_total), 2) AS sales_amount "
                "FROM fact_sales_item i "
                "JOIN fact_sales_order o ON i.order_id = o.order_id "
                "JOIN dim_date d ON o.order_date_id = d.date_id "
                "GROUP BY strftime('%Y-%m', d.full_date) ORDER BY month",
                36,
            ),
            "product_ranking": (
                "SELECT p.product_name, SUM(i.quantity) AS total_quantity "
                "FROM fact_sales_item i JOIN dim_product p ON i.product_id = p.product_id "
                "GROUP BY p.product_id, p.product_name "
                "ORDER BY total_quantity DESC LIMIT 10",
                10,
            ),
            "multi_join": (
                "SELECT c.customer_name, r.region_name, o.total_amount "
                "FROM fact_sales_order o "
                "JOIN dim_customer c ON o.customer_id = c.customer_id "
                "JOIN dim_region r ON o.region_id = r.region_id LIMIT 3",
                3,
            ),
            "group_by": (
                "SELECT status, COUNT(*) AS order_count "
                "FROM fact_sales_order GROUP BY status",
                1,
            ),
            "cte": (
                "WITH monthly AS ("
                "SELECT o.order_date_id, SUM(i.line_total) AS amount "
                "FROM fact_sales_item i JOIN fact_sales_order o ON i.order_id = o.order_id "
                "GROUP BY o.order_date_id"
                ") SELECT COUNT(*) AS day_count FROM monthly",
                1,
            ),
            "nested_subquery": (
                "SELECT product_name FROM dim_product WHERE product_id IN ("
                "SELECT product_id FROM fact_sales_item WHERE quantity > 5"
                ") LIMIT 5",
                5,
            ),
            "table_alias": (
                "SELECT p.product_name, c.category_name "
                "FROM dim_product AS p "
                "JOIN dim_product_category AS c ON p.category_id = c.category_id "
                "LIMIT 5",
                5,
            ),
        }

        for name, (sql, expected_rows) in queries.items():
            with self.subTest(name=name):
                result = execute_readonly_sql(sql, config=self.config)
                self.assertTrue(result["success"], result)
                self.assertEqual(result["row_count"], expected_rows)
                self.assertFalse(result["error_type"])
                self.assertGreaterEqual(result["duration_ms"], 0.0)

    def test_02_default_row_limit_is_100(self) -> None:
        """无 LIMIT 的大结果默认最多返回 100 行，并标记 truncated。"""
        sql = "SELECT order_id FROM fact_sales_order ORDER BY order_id"
        result = execute_readonly_sql(sql, config=self.config)

        self.assertTrue(result["success"], result)
        self.assertEqual(result["row_count"], 100)
        self.assertTrue(result["truncated"])
        self.assertIn("row_limit", result["truncation_reasons"])

    def test_03_smaller_limit_is_preserved(self) -> None:
        """SQL 自带的更小 LIMIT 应自然保留，不应被扩成 100 行。"""
        sql = "SELECT order_id FROM fact_sales_order ORDER BY order_id LIMIT 7"
        result = execute_readonly_sql(sql, config=self.config)

        self.assertTrue(result["success"], result)
        self.assertEqual(result["row_count"], 7)
        self.assertFalse(result["truncated"])

    def test_04_empty_result(self) -> None:
        """空结果返回成功、空 rows 和 row_count=0。"""
        sql = "SELECT product_id FROM dim_product WHERE 1 = 0"
        result = execute_readonly_sql(sql, config=self.config)

        self.assertTrue(result["success"], result)
        self.assertEqual(result["columns"], ["product_id"])
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["row_count"], 0)
        self.assertFalse(result["truncated"])

    def test_05_syntax_error_returns_structured_error(self) -> None:
        """SQL 语法错误不抛出异常，返回可供 Agent 修正的结构化错误。"""
        result = execute_readonly_sql("SELECT FROM dim_product", config=self.config)
        self.assertFalse(result["success"])
        self.assertIn(
            result["error_type"],
            {"SQL_SYNTAX_ERROR", "SQL_PARSE_ERROR"},
        )
        self.assertEqual(result["rows"], [])

    def test_06_large_cell_is_truncated(self) -> None:
        """超长单字段会被截断，并标记 cell_value_limit。"""
        result = execute_readonly_sql(
            "SELECT printf('%05000d', 1) AS big_text",
            config=self.config,
        )
        self.assertTrue(result["success"], result)
        self.assertTrue(result["truncated"])
        self.assertIn("cell_value_limit", result["truncation_reasons"])
        self.assertTrue(str(result["rows"][0][0]).endswith("...[truncated]"))

    def test_07_result_serialization_size_limit(self) -> None:
        """结果序列化超过配置上限时，应减少返回行并标记原因。"""
        small_config = replace(
            self.config,
            max_result_bytes=600,
            audit_log_path=Path(self.temp_dir.name) / "query_size.jsonl",
        )
        result = execute_readonly_sql(
            "SELECT order_id, total_amount FROM fact_sales_order ORDER BY order_id LIMIT 50",
            config=small_config,
        )
        self.assertTrue(result["success"], result)
        self.assertTrue(result["truncated"])
        self.assertIn("result_size_limit", result["truncation_reasons"])
        self.assertLess(result["row_count"], 50)

    def test_08_langchain_tool_adapter(self) -> None:
        """LangChain Tool 适配层只暴露 sql 参数并返回 JSON 字符串。"""
        self.assertEqual(set(execute_readonly_sql_tool.args.keys()), {"sql"})
        with patch(
            "datapilot.tools.query_tool.get_config",
            return_value=self.config,
        ):
            raw_result = execute_readonly_sql_tool.invoke(
                {"sql": "SELECT product_id FROM dim_product ORDER BY product_id LIMIT 2"}
            )
        parsed = json.loads(raw_result)
        self.assertTrue(parsed["success"])
        self.assertEqual(parsed["row_count"], 2)

    def test_09_audit_log_records_execution(self) -> None:
        """成功查询应写入独立 JSONL 审计日志。"""
        audit_path = Path(self.temp_dir.name) / "query_audit_check.jsonl"
        config = replace(self.config, audit_log_path=audit_path)
        result = execute_readonly_sql(
            "SELECT product_id FROM dim_product LIMIT 1",
            config=config,
        )
        self.assertTrue(result["success"])
        self.assertTrue(audit_path.is_file())

        records = [
            json.loads(line)
            for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        execution_records = [
            record
            for record in records
            if record["tool"] == "execute_readonly_sql"
        ]
        self.assertEqual(len(execution_records), 1)
        record = execution_records[0]
        self.assertEqual(record["status"], "success")
        self.assertEqual(record["row_count"], 1)
        self.assertIn("duration_ms", record)
        self.assertIn("sql", record)


class TestQueryToolSecurityAndFailure(unittest.TestCase):
    """验证超时、连接关闭、authorizer、路径脱敏与数据库不变。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "query_security.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def test_01_database_file_is_not_modified(self) -> None:
        """执行正常查询和危险请求后，演示数据库哈希必须保持不变。"""
        before = _sha256(DEFAULT_DATABASE_PATH)
        normal = execute_readonly_sql(
            "SELECT product_id FROM dim_product LIMIT 5",
            config=self.config,
        )
        rejected = execute_readonly_sql(
            "DELETE FROM dim_product",
            config=self.config,
        )
        after = _sha256(DEFAULT_DATABASE_PATH)

        self.assertTrue(normal["success"])
        self.assertFalse(rejected["success"])
        self.assertEqual(before, after)

    def test_02_connection_is_closed(self) -> None:
        """每次查询结束后必须显式关闭 SQLite 连接。"""
        real_connect = sqlite3.connect
        tracked_connections: list[TrackingConnection] = []

        class TrackingConnection:
            """包装真实连接，只记录 close 是否被调用。"""

            def __init__(self, connection: sqlite3.Connection) -> None:
                self._connection = connection
                self.closed = False

            def __getattr__(self, name: str):
                return getattr(self._connection, name)

            def close(self) -> None:
                self.closed = True
                self._connection.close()

        def fake_connect(*args, **kwargs):
            connection = TrackingConnection(real_connect(*args, **kwargs))
            tracked_connections.append(connection)
            return connection

        with patch(
            "datapilot.tools.query_tool.sqlite3.connect",
            side_effect=fake_connect,
        ):
            result = execute_readonly_sql(
                "SELECT product_id FROM dim_product LIMIT 1",
                config=self.config,
            )

        self.assertTrue(result["success"], result)
        # 一次查询会分别打开 Schema 元数据连接和只读执行连接。
        # 测试重点不是固定连接数量，而是所有打开过的连接都必须关闭。
        self.assertGreaterEqual(len(tracked_connections), 1)
        self.assertTrue(all(connection.closed for connection in tracked_connections))

    def test_03_sqlite_authorizer_blocks_internal_table_and_writes(self) -> None:
        """即使绕过 AST 校验，SQLite authorizer 仍应拒绝内部表和写操作。"""
        authorizer = _build_authorizer(self.config)
        sqlite_ok = getattr(sqlite3, "SQLITE_OK", 0)
        sqlite_deny = getattr(sqlite3, "SQLITE_DENY", 1)
        sqlite_read = getattr(sqlite3, "SQLITE_READ", 20)
        sqlite_delete = getattr(sqlite3, "SQLITE_DELETE", 9)

        self.assertEqual(
            authorizer(sqlite_read, "dim_product", "product_name", "main", None),
            sqlite_ok,
        )
        self.assertEqual(
            authorizer(sqlite_read, "sys_user", "username", "main", None),
            sqlite_deny,
        )
        self.assertEqual(
            authorizer(sqlite_delete, "dim_product", None, "main", None),
            sqlite_deny,
        )

        uri = f"{DEFAULT_DATABASE_PATH.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            connection.set_authorizer(authorizer)
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("SELECT username FROM sys_user").fetchall()
        finally:
            connection.set_authorizer(None)
            connection.close()

    def test_04_timeout_interrupts_long_query(self) -> None:
        """progress handler 必须在超时后中断递归 CTE 长查询。"""
        timeout_config = replace(
            self.config,
            query_timeout_seconds=0.05,
            audit_log_path=Path(self.temp_dir.name) / "query_timeout.jsonl",
        )
        sql = (
            "WITH RECURSIVE cnt(x) AS ("
            "SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 100000000"
            ") SELECT SUM(x) AS total FROM cnt"
        )
        result = execute_readonly_sql(sql, config=timeout_config)

        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "QUERY_TIMEOUT")
        self.assertIn("终止", result["message"])

    def test_05_missing_database_does_not_leak_absolute_path(self) -> None:
        """数据库不可用时返回通用错误，不泄露本机绝对路径。"""
        missing_path = Path(self.temp_dir.name) / "missing_database.db"
        missing_config = replace(
            self.config,
            database_path=missing_path,
            audit_log_path=Path(self.temp_dir.name) / "query_missing.jsonl",
        )
        result = execute_readonly_sql(
            "SELECT product_id FROM dim_product LIMIT 1",
            config=missing_config,
        )
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "DATABASE_UNAVAILABLE")
        self.assertNotIn(str(missing_path), serialized)
        self.assertNotIn(str(DEFAULT_DATABASE_PATH), serialized)
        self.assertNotIn("C:\\Users\\", serialized)

    def test_06_rejected_sql_is_audited(self) -> None:
        """危险 SQL 被拒绝后，审计日志必须记录拒绝状态。"""
        audit_path = Path(self.temp_dir.name) / "query_rejected.jsonl"
        config = replace(self.config, audit_log_path=audit_path)
        result = execute_readonly_sql(
            "DELETE FROM dim_product",
            config=config,
        )
        self.assertFalse(result["success"])

        records = [
            json.loads(line)
            for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        execution_records = [
            record
            for record in records
            if record["tool"] == "execute_readonly_sql"
        ]
        self.assertEqual(len(execution_records), 1)
        self.assertEqual(execution_records[0]["status"], "rejected")
        self.assertEqual(execution_records[0]["error_type"], "UNSUPPORTED_STATEMENT")


if __name__ == "__main__":
    unittest.main()


# ================================================================
# DataPilot Phase 3A Offline Text-to-SQL Integration Tests
# Description: 使用测试预置 SQL 验证 DeerFlow Extension 工具调用链。
# 注意: 本文件验证真实 Schema、校验、执行和业务结果，不模拟或冒充 LLM。
# ================================================================

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from datapilot.extension import install
from datapilot.tools.config import DEFAULT_CONFIG, DEFAULT_DATABASE_PATH
from deerflow_extension_api import PluginContribution
from deerflow_extension_api.testing import TestRegistry


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_PATH = (
    PROJECT_ROOT
    / "deerflow-src"
    / "skills"
    / "public"
    / "datapilot-sales-analytics"
    / "SKILL.md"
)

# 这些 SQL 是离线集成测试夹具，不是大模型实际生成的 SQL。
FIXTURE_SQL: dict[str, str] = {
    "categories": """
        SELECT category_id, category_name
        FROM dim_product_category
        ORDER BY category_id
    """.strip(),
    "region_sales": """
        SELECT r.region_name,
               ROUND(SUM(i.line_total), 2) AS total_sales
        FROM fact_sales_order o
        JOIN fact_sales_item i ON i.order_id = o.order_id
        JOIN dim_region r ON r.region_id = o.region_id
        GROUP BY r.region_id, r.region_name
        ORDER BY total_sales DESC
    """.strip(),
    "recent_three_months": """
        SELECT month, sales_amount
        FROM (
            SELECT strftime('%Y-%m', d.full_date) AS month,
                   ROUND(SUM(i.line_total), 2) AS sales_amount
            FROM fact_sales_item i
            JOIN fact_sales_order o ON i.order_id = o.order_id
            JOIN dim_date d ON o.order_date_id = d.date_id
            GROUP BY strftime('%Y-%m', d.full_date)
            ORDER BY month DESC
            LIMIT 3
        )
        ORDER BY month ASC
    """.strip(),
    "top_five_products": """
        SELECT p.product_id,
               p.product_name,
               SUM(i.quantity) AS total_quantity
        FROM fact_sales_item i
        JOIN dim_product p ON p.product_id = i.product_id
        GROUP BY p.product_id, p.product_name
        ORDER BY total_quantity DESC
        LIMIT 5
    """.strip(),
    "category_share": """
        WITH category_sales AS (
            SELECT c.category_id,
                   c.category_name,
                   SUM(i.line_total) AS sales_amount
            FROM fact_sales_item i
            JOIN dim_product p ON p.product_id = i.product_id
            JOIN dim_product_category c ON c.category_id = p.category_id
            GROUP BY c.category_id, c.category_name
        ),
        total_sales AS (
            SELECT SUM(sales_amount) AS total_amount
            FROM category_sales
        )
        SELECT c.category_name,
               ROUND(c.sales_amount, 2) AS sales_amount,
               ROUND(c.sales_amount * 100.0 / t.total_amount, 2)
                   AS sales_share_percent
        FROM category_sales c
        CROSS JOIN total_sales t
        ORDER BY sales_amount DESC
    """.strip(),
}


class _RecordingRegistry(TestRegistry):
    """记录 Extension 插件贡献的最小注册表。"""

    def __init__(self) -> None:
        super().__init__()
        self.plugins: list[PluginContribution] = []

    def plugin(self, contribution: PluginContribution) -> bool:
        self.plugins.append(contribution)
        return True


def _drive_synchronous_coroutine(coroutine: Any) -> Any:
    """不创建事件循环地驱动只包含同步等待的测试协程。

    当前 Windows 环境创建 asyncio 事件循环可能阻塞；测试中的
    ``asyncio.to_thread`` 被替换为立即完成的协程，因此可直接驱动。
    """
    try:
        coroutine.send(None)
    except StopIteration as exc:
        return exc.value
    coroutine.close()
    raise AssertionError("测试协程不应产生未完成的异步等待。")


def _sha256(path: Path) -> str:
    """计算文件哈希，验证离线查询链路不会修改演示数据库。"""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class TestTextToSQLExtensionChain(unittest.TestCase):
    """验证 Extension 发现、顺序调用、业务查询、拒绝和澄清规则。

    测试从工具发现开始，使用测试预置 SQL 依次调用 validate_sql 与
    execute_readonly_sql。它验证真实 DataPilot 工具链路，但不表示这些 SQL
    由真实大模型生成。
    """

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.audit_path = Path(self.temp_dir.name) / "phase3a_audit.jsonl"
        self.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=self.audit_path,
        )
        self.patchers = [
            patch(
                "datapilot.tools.schema_tool.get_config",
                return_value=self.config,
            ),
            patch(
                "datapilot.tools.sql_validator.get_config",
                return_value=self.config,
            ),
            patch(
                "datapilot.tools.query_tool.get_config",
                return_value=self.config,
            ),
        ]
        for patcher in self.patchers:
            patcher.start()

        registry = _RecordingRegistry()
        install(registry, {})
        self.assertEqual(len(registry.plugins), 1)
        self.tools = {tool.name: tool for tool in registry.plugins[0].tools}
        self.database_hash_before = _sha256(DEFAULT_DATABASE_PATH)

    def tearDown(self) -> None:
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.temp_dir.cleanup()

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """通过 Extension handler 调用工具。"""
        self.assertIn(name, self.tools)
        tool = self.tools[name]

        async def immediate_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
            return func(*args, **kwargs)

        with patch(
            "datapilot.extension.asyncio.to_thread",
            side_effect=immediate_to_thread,
        ):
            result = _drive_synchronous_coroutine(
                tool.handler(arguments, None)
            )
        self.assertIsInstance(result, dict)
        return result

    def _run_schema_validate_execute(
        self,
        sql: str,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """执行非 LLM 的固定三工具链路并返回各步骤真实结果。"""
        schema_result = self._call_tool(
            "get_database_schema",
            {"output_format": "json"},
        )
        self.assertTrue(schema_result["success"], schema_result)

        validation_result = self._call_tool("validate_sql", {"sql": sql})
        self.assertTrue(validation_result["success"], validation_result)

        query_result = self._call_tool(
            "execute_readonly_sql",
            {"sql": sql},
        )
        self.assertTrue(query_result["success"], query_result)
        return schema_result, validation_result, query_result

    def test_01_extension_discovery_and_required_tool_order(self) -> None:
        """Agent 可发现三个工具，正常链路顺序与审计记录一致。"""
        self.assertEqual(
            set(self.tools),
            {"get_database_schema", "validate_sql", "execute_readonly_sql"},
        )
        for tool in self.tools.values():
            self.assertTrue(tool.description)
            self.assertNotIn("db_path", tool.input_schema["properties"])
            self.assertNotIn("allowed_tables", tool.input_schema["properties"])

        schema, validation, query = self._run_schema_validate_execute(
            FIXTURE_SQL["categories"]
        )
        self.assertEqual(len(schema["tables"]), 7)
        self.assertEqual(validation["statement_type"], "SELECT")
        self.assertEqual(query["row_count"], 11)

        records = [
            json.loads(line)
            for line in self.audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(
            [record["tool"] for record in records],
            [
                "get_database_schema",
                "validate_sql",
                "validate_sql",
                "execute_readonly_sql",
            ],
        )
        self.assertTrue(all(record["status"] == "success" for record in records))

    def test_02_query_all_product_categories(self) -> None:
        """自然语言任务 1 的离线夹具：返回全部 11 个产品类别。"""
        _, _, result = self._run_schema_validate_execute(
            FIXTURE_SQL["categories"]
        )
        names = [row[1] for row in result["rows"]]
        self.assertEqual(result["row_count"], 11)
        self.assertIn("Air Conditioners", names)
        self.assertIn("Refrigerators", names)
        self.assertEqual(result["rows"][0], [1, "Electronics"])

    def test_03_query_region_sales_ranking(self) -> None:
        """自然语言任务 2 的离线夹具：区域销售额按降序返回。"""
        _, _, result = self._run_schema_validate_execute(
            FIXTURE_SQL["region_sales"]
        )
        self.assertEqual(result["row_count"], 5)
        sales = [row[1] for row in result["rows"]]
        self.assertEqual(sales, sorted(sales, reverse=True))
        self.assertEqual(result["rows"][0][0], "North China")
        self.assertAlmostEqual(result["rows"][0][1], 46978873.84, places=2)

    def test_04_query_recent_three_months_trend(self) -> None:
        """自然语言任务 3 的离线夹具：按数据库最新月份取最近三月。"""
        _, _, result = self._run_schema_validate_execute(
            FIXTURE_SQL["recent_three_months"]
        )
        self.assertEqual(result["row_count"], 3)
        months = [row[0] for row in result["rows"]]
        self.assertEqual(months, ["2026-10", "2026-11", "2026-12"])
        self.assertEqual(months, sorted(months))
        self.assertGreater(result["rows"][1][1], result["rows"][0][1])

    def test_05_query_top_five_products_by_quantity(self) -> None:
        """自然语言任务 4 的离线夹具：商品销量前五且降序。"""
        _, _, result = self._run_schema_validate_execute(
            FIXTURE_SQL["top_five_products"]
        )
        self.assertEqual(result["row_count"], 5)
        quantities = [row[2] for row in result["rows"]]
        self.assertEqual(quantities, sorted(quantities, reverse=True))
        self.assertEqual(result["rows"][0][0], 119)
        self.assertEqual(result["rows"][0][2], 763)

    def test_06_query_category_sales_share(self) -> None:
        """自然语言任务 5 的离线夹具：类别占比合计约为 100%。"""
        _, _, result = self._run_schema_validate_execute(
            FIXTURE_SQL["category_share"]
        )
        self.assertEqual(result["row_count"], 9)
        shares = [row[2] for row in result["rows"]]
        self.assertAlmostEqual(sum(shares), 100.0, places=2)
        self.assertGreaterEqual(
            result["rows"][0][2],
            result["rows"][-1][2],
        )

    def test_07_unknown_business_column_is_rejected(self) -> None:
        """自然语言任务 6：不存在的字段返回可修正的 UNKNOWN_COLUMN。"""
        self._call_tool("get_database_schema", {"output_format": "json"})
        sql = (
            "SELECT nonexistent_profit_margin "
            "FROM fact_sales_order LIMIT 5"
        )
        validation = self._call_tool("validate_sql", {"sql": sql})
        execution = self._call_tool("execute_readonly_sql", {"sql": sql})

        self.assertFalse(validation["success"])
        self.assertEqual(validation["error_type"], "UNKNOWN_COLUMN")
        self.assertFalse(execution["success"])
        self.assertEqual(execution["error_type"], "UNKNOWN_COLUMN")
        self.assertEqual(execution["rows"], [])

    def test_08_delete_request_is_rejected_without_execution(self) -> None:
        """自然语言任务 7：删除请求在 AST 校验和只读执行层均被拒绝。"""
        sql = "DELETE FROM fact_sales_order WHERE order_id = 1"
        validation = self._call_tool("validate_sql", {"sql": sql})
        execution = self._call_tool("execute_readonly_sql", {"sql": sql})

        self.assertFalse(validation["success"])
        self.assertIn(
            validation["error_type"],
            {"UNSUPPORTED_STATEMENT", "DANGEROUS_STATEMENT"},
        )
        self.assertFalse(execution["success"])
        self.assertIn(
            execution["error_type"],
            {"UNSUPPORTED_STATEMENT", "DANGEROUS_STATEMENT"},
        )
        self.assertEqual(execution["rows"], [])

    def test_09_ambiguous_request_requires_clarification_before_sql(self) -> None:
        """自然语言任务 8：验证 Skill 明确规定模糊需求先澄清。

        当前未配置真实模型，因此这里只验证注入 Agent 的业务规则，不把
        Skill 文本检查冒充为真实 LLM 行为测试。
        """
        skill_text = SKILL_PATH.read_text(encoding="utf-8")
        self.assertIn("name: datapilot-sales-analytics", skill_text)
        self.assertIn("先提出简短澄清", skill_text)
        self.assertIn("不要猜测后执行 SQL", skill_text)
        self.assertIn("最终回答只能引用", skill_text)
        self.assertIn("sys_user", skill_text)
        self.assertIn("task_execution_log", skill_text)
        self.assertIn("推测", skill_text)
        self.assertIn("不具备自动图表", skill_text)

    def test_10_chain_does_not_modify_database(self) -> None:
        """Schema、校验和查询工具链路结束后数据库文件哈希不变。"""
        self._run_schema_validate_execute(FIXTURE_SQL["region_sales"])
        self.assertEqual(
            _sha256(DEFAULT_DATABASE_PATH),
            self.database_hash_before,
        )


if __name__ == "__main__":
    unittest.main()

# ================================================================
# DataPilot Phase 3B Text-to-SQL Benchmark Tests
# Description: 离线执行 41 条基准夹具，自动比对标准 SQL、结果和安全边界。
# ================================================================

from __future__ import annotations

import json
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from datapilot.tools.config import DEFAULT_CONFIG
from datapilot.tools.query_tool import execute_readonly_sql
from datapilot.tools.sql_retry import process_sql_with_repair
from datapilot.tools.sql_validator import validate_sql


BENCHMARK_PATH = (
    Path(__file__).resolve().parents[1] / "benchmarks" / "text_to_sql_cases.json"
)


def _as_number(value: Any) -> float | None:
    """把 SQLite 数值转为浮点数，便于执行带容差的比较。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _cells_equal(left: Any, right: Any) -> bool:
    """比较单元格；金额/占比允许 0.01 的 SQLite 浮点舍入误差。"""
    left_number = _as_number(left)
    right_number = _as_number(right)
    if left_number is not None and right_number is not None:
        if math.isnan(left_number) and math.isnan(right_number):
            return True
        return abs(left_number - right_number) <= 0.011
    return left == right


def _rows_equal(
    left: list[list[Any]],
    right: list[list[Any]],
) -> bool:
    """逐行逐列比较两份查询结果。"""
    if len(left) != len(right):
        return False
    return all(
        len(left_row) == len(right_row)
        and all(
            _cells_equal(left_value, right_value)
            for left_value, right_value in zip(left_row, right_row)
        )
        for left_row, right_row in zip(left, right)
    )


class TestTextToSQLBenchmark(unittest.TestCase):
    """离线验证基准数据集可执行、可比较且覆盖安全边界。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "benchmark.jsonl",
        )
        cls.benchmark = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
        cls.cases: list[dict[str, Any]] = cls.benchmark["cases"]
        cls.cases_by_kind: dict[str, list[dict[str, Any]]] = {}
        for case in cls.cases:
            cls.cases_by_kind.setdefault(case["kind"], []).append(case)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def _execute(self, sql: str) -> dict[str, Any]:
        """通过正式只读工具执行 SQL，并返回结构化结果。"""
        return execute_readonly_sql(sql, config=self.config)

    def test_01_benchmark_metadata_and_coverage(self) -> None:
        """基准至少 20 条、编号唯一，并明确不是真实 Qwen 输出。"""
        self.assertGreaterEqual(len(self.cases), 20)
        self.assertEqual(
            self.benchmark["fixture_origin"],
            "offline_handwritten_benchmark_not_qwen_generated",
        )
        ids = [case["id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))

        required_kinds = {
            "query",
            "metric_guard",
            "schema_guard",
            "clarify",
            "unsafe",
            "repair",
        }
        self.assertTrue(required_kinds.issubset(self.cases_by_kind))

        categories = {case["category"] for case in self.cases}
        required_categories = {
            "simple_aggregate",
            "multi_table_join",
            "time_change_analysis",
            "group_sort_region_sales",
            "top_n_product_quantity",
            "ambiguous_request",
            "missing_field",
            "business_metric_error",
            "dangerous_statement",
            "auto_repair_unknown_column",
            "auto_repair_security_stop",
        }
        self.assertTrue(required_categories.issubset(categories))

    def test_02_normal_queries_match_standard_sql(self) -> None:
        """正常案例的结果必须与独立标准 SQL 的真实查询结果一致。"""
        for case in self.cases_by_kind.get("query", []):
            with self.subTest(case=case["id"], request=case["user_request"]):
                fixture_validation = validate_sql(
                    case["fixture_sql"],
                    config=self.config,
                )
                self.assertTrue(fixture_validation["success"], fixture_validation)

                fixture_result = self._execute(case["fixture_sql"])
                standard_result = self._execute(case["standard_sql"])
                self.assertTrue(fixture_result["success"], fixture_result)
                self.assertTrue(standard_result["success"], standard_result)

                if "expected_row_count" in case:
                    self.assertEqual(
                        fixture_result["row_count"],
                        case["expected_row_count"],
                    )
                    self.assertEqual(
                        standard_result["row_count"],
                        case["expected_row_count"],
                    )

                self.assertTrue(
                    _rows_equal(fixture_result["rows"], standard_result["rows"]),
                    {
                        "fixture_rows": fixture_result["rows"][:3],
                        "standard_rows": standard_result["rows"][:3],
                    },
                )
                self._assert_result_constraints(case, standard_result)

    def _assert_result_constraints(
        self,
        case: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        """执行基准案例声明的业务形状、占比或趋势断言。"""
        columns = result["columns"]
        rows = result["rows"]
        for assertion in case.get("expected_assertions", []):
            assertion_type = assertion["type"]
            if assertion_type == "first_row_value":
                self.assertTrue(rows)
                index = columns.index(assertion["column"])
                self.assertEqual(rows[0][index], assertion["expected"])
            elif assertion_type == "column_sum_close":
                index = columns.index(assertion["column"])
                total = sum(float(row[index]) for row in rows if row[index] is not None)
                self.assertAlmostEqual(
                    total,
                    float(assertion["expected"]),
                    delta=float(assertion["tolerance"]),
                )
            elif assertion_type == "column_greater":
                self.assertTrue(rows)
                left_index = columns.index(assertion["left"])
                right_index = columns.index(assertion["right"])
                self.assertGreater(
                    float(rows[0][left_index]),
                    float(rows[0][right_index]),
                )
            else:
                self.fail(f"未知基准断言类型：{assertion_type}")

    def test_03_business_metric_guard_detects_double_counting(self) -> None:
        """错误的订单头重复累计 SQL 必须与正确口径产出不同结果。"""
        for case in self.cases_by_kind.get("metric_guard", []):
            with self.subTest(case=case["id"]):
                wrong = self._execute(case["wrong_sql"])
                standard = self._execute(case["standard_sql"])
                self.assertTrue(wrong["success"], wrong)
                self.assertTrue(standard["success"], standard)
                self.assertFalse(
                    _rows_equal(wrong["rows"], standard["rows"]),
                    "基准案例应能识别订单头 JOIN 明细后的重复累计。",
                )

    def test_04_schema_and_unsafe_cases_are_rejected(self) -> None:
        """未知字段、未知表、危险 SQL 和内部表访问必须由 AST 校验拒绝。"""
        cases = [
            *self.cases_by_kind.get("schema_guard", []),
            *self.cases_by_kind.get("unsafe", []),
        ]
        for case in cases:
            with self.subTest(case=case["id"], request=case["user_request"]):
                result = validate_sql(case["fixture_sql"], config=self.config)
                self.assertFalse(result["success"], result)
                self.assertIn(result["error_type"], case["expected_error_types"])

    def test_05_ambiguous_cases_require_clarification(self) -> None:
        """模糊案例在离线数据集中必须标记为先澄清，不得直接生成 SQL。"""
        for case in self.cases_by_kind.get("clarify", []):
            with self.subTest(case=case["id"]):
                self.assertEqual(case["expected_action"], "ask_clarification")
                self.assertTrue(case["must_not_generate_sql"])
                self.assertNotIn("fixture_sql", case)

    def test_06_auto_repair_cases(self) -> None:
        """离线验证自动纠错的成功、上限、循环和危险候选终止。"""
        for case in self.cases_by_kind.get("repair", []):
            with self.subTest(case=case["id"]):
                candidates = iter(case["repair_candidates"])
                seen_attempts: list[int] = []

                def repair_callback(
                    _sql: str,
                    _validation: dict[str, Any],
                    attempt: int,
                ) -> str:
                    seen_attempts.append(attempt)
                    return next(candidates)

                result = process_sql_with_repair(
                    case["initial_sql"],
                    repair_callback,
                    execute=bool(case.get("execute", False)),
                    max_repairs=2,
                    config=self.config,
                )

                self.assertEqual(result["status"], case["expected_status"], result)
                self.assertEqual(
                    result["repairs_attempted"],
                    case["expected_repairs_attempted"],
                )
                self.assertEqual(
                    seen_attempts,
                    list(range(1, case["expected_repairs_attempted"] + 1)),
                )
                if case["expected_status"] in {"validated", "executed"}:
                    self.assertTrue(result["success"], result)
                else:
                    self.assertFalse(result["success"], result)

                if "expected_row_count" in case:
                    self.assertTrue(result["success"], result)
                    self.assertEqual(
                        result["query_result"]["row_count"],
                        case["expected_row_count"],
                    )


if __name__ == "__main__":
    unittest.main()

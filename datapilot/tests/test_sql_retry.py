# ================================================================
# DataPilot Phase 3B SQL Auto-Repair Tests
# Description: 验证有限次数纠错、安全终止、循环保护和真实只读执行。
# ================================================================

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from datapilot.tools.config import DEFAULT_CONFIG
from datapilot.tools.sql_retry import process_sql_with_repair


VALID_SQL = "SELECT product_id, product_name FROM dim_product ORDER BY product_id LIMIT 2"
SYNTAX_ERROR_SQL = "SELECT FROM dim_product"
UNKNOWN_COLUMN_SQL = "SELECT missing_column FROM dim_product"


class TestSQLAutoRepair(unittest.TestCase):
    """覆盖自动纠错的正常路径、失败路径和安全边界。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.config = replace(
            DEFAULT_CONFIG,
            audit_log_path=Path(cls.temp_dir.name) / "sql_retry.jsonl",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    def _run(
        self,
        initial_sql: str,
        repair_callback,
        *,
        execute: bool = False,
        max_repairs: int = 2,
    ):
        """使用隔离的审计日志执行纠错流程。"""
        return process_sql_with_repair(
            initial_sql,
            repair_callback,
            execute=execute,
            max_repairs=max_repairs,
            config=self.config,
        )

    def test_01_initial_valid_sql_needs_no_repair(self) -> None:
        """初始 SQL 已通过校验时，不调用修正回调。"""
        calls: list[str] = []

        result = self._run(VALID_SQL, lambda sql, _error, _attempt: calls.append(sql))

        self.assertTrue(result["success"], result)
        self.assertEqual(result["status"], "validated")
        self.assertEqual(result["repairs_attempted"], 0)
        self.assertEqual(calls, [])
        self.assertEqual(len(result["attempts"]), 1)

    def test_02_one_repair_success(self) -> None:
        """未知字段错误可由模型修正一次后通过校验。"""
        callbacks: list[tuple[str, str, int]] = []

        def repair(sql: str, error: dict, attempt: int) -> str:
            callbacks.append((sql, error["error_type"], attempt))
            return VALID_SQL

        result = self._run(UNKNOWN_COLUMN_SQL, repair)

        self.assertTrue(result["success"], result)
        self.assertEqual(result["status"], "validated")
        self.assertEqual(result["repairs_attempted"], 1)
        self.assertEqual(result["final_sql"], VALID_SQL)
        self.assertEqual(callbacks, [(UNKNOWN_COLUMN_SQL, "UNKNOWN_COLUMN", 1)])
        self.assertEqual(len(result["attempts"]), 2)

    def test_03_two_repairs_success_and_initial_not_counted(self) -> None:
        """两次修正内成功，且初始 SQL 不计入 max_repairs。"""
        candidates = iter(
            [
                "SELECT still_missing FROM dim_product",
                VALID_SQL,
            ]
        )
        attempts: list[int] = []

        def repair(_sql: str, _error: dict, attempt: int) -> str:
            attempts.append(attempt)
            return next(candidates)

        result = self._run(UNKNOWN_COLUMN_SQL, repair, max_repairs=2)

        self.assertTrue(result["success"], result)
        self.assertEqual(result["repairs_attempted"], 2)
        self.assertEqual(attempts, [1, 2])
        self.assertEqual(len(result["attempts"]), 3)

    def test_04_exhausted_after_two_repairs(self) -> None:
        """连续两次仍未修正时返回 repair_exhausted。"""
        repairs = iter(
            [
                "SELECT missing_one FROM dim_product",
                "SELECT missing_two FROM dim_product",
            ]
        )

        result = self._run(UNKNOWN_COLUMN_SQL, lambda *_args: next(repairs))

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "repair_exhausted")
        self.assertEqual(result["repairs_attempted"], 2)

    def test_05_zero_repairs_is_enforced(self) -> None:
        """max_repairs=0 时不允许调用模型修正。"""
        called = False

        def repair(*_args) -> str:
            nonlocal called
            called = True
            return VALID_SQL

        result = self._run(SYNTAX_ERROR_SQL, repair, max_repairs=0)

        self.assertFalse(called)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "repair_exhausted")
        self.assertEqual(result["repairs_attempted"], 0)

    def test_06_loop_detection(self) -> None:
        """模型返回与初始 SQL 相同的指纹时立即停止。"""
        result = self._run(
            UNKNOWN_COLUMN_SQL,
            lambda *_args: f"  {UNKNOWN_COLUMN_SQL.upper()} ; ",
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "repair_loop_detected")
        self.assertEqual(result["error_type"], "REPAIR_LOOP_DETECTED")
        self.assertEqual(result["repairs_attempted"], 1)

    def test_07_invalid_and_missing_candidates(self) -> None:
        """None、空字符串和非字符串候选均返回结构化错误。"""
        cases = [
            (None, "repair_aborted", "REPAIR_ABORTED"),
            ("   ", "invalid_repair_candidate", "INVALID_REPAIR_CANDIDATE"),
            (123, "invalid_repair_candidate", "INVALID_REPAIR_CANDIDATE"),
        ]
        for candidate, expected_status, expected_error in cases:
            with self.subTest(candidate=candidate):
                result = self._run(
                    UNKNOWN_COLUMN_SQL,
                    lambda *_args, value=candidate: value,
                )
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], expected_status)
                self.assertEqual(result["error_type"], expected_error)

    def test_08_callback_exception_is_sanitized(self) -> None:
        """回调异常不泄露本机路径或异常细节。"""

        def broken_callback(*_args):
            raise RuntimeError(r"C:\secret\api_key.txt")

        result = self._run(UNKNOWN_COLUMN_SQL, broken_callback)

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "repair_callback_error")
        self.assertNotIn("secret", str(result).lower())
        self.assertNotIn(r"C:\secret", str(result))

    def test_09_dangerous_initial_sql_stops_before_callback(self) -> None:
        """DELETE 等安全拒绝立即终止，不进入自动纠错。"""
        called = False

        def repair(*_args) -> str:
            nonlocal called
            called = True
            return VALID_SQL

        result = self._run("DELETE FROM fact_sales_order", repair)

        self.assertFalse(called)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "security_rejected")
        self.assertEqual(result["repairs_attempted"], 0)

    def test_10_repair_cannot_bypass_security(self) -> None:
        """可修复错误之后的候选若变成危险 SQL、多语句或内部表访问，立即终止。"""
        dangerous_candidates = {
            "delete": (
                "DELETE FROM fact_sales_order",
                "security_rejected",
                "UNSUPPORTED_STATEMENT",
            ),
            "multiple": (
                "SELECT product_id FROM dim_product; DROP TABLE dim_product",
                "security_rejected",
                "MULTIPLE_STATEMENTS",
            ),
            "internal": (
                "SELECT username FROM sys_user",
                "security_rejected",
                "UNAUTHORIZED_TABLE",
            ),
        }
        for name, (candidate, status, error_type) in dangerous_candidates.items():
            with self.subTest(name=name):
                result = self._run(
                    UNKNOWN_COLUMN_SQL,
                    lambda *_args, sql=candidate: sql,
                )
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], status)
                self.assertEqual(result["error_type"], error_type)
                self.assertEqual(result["repairs_attempted"], 1)

    def test_11_execute_false_does_not_query_database(self) -> None:
        """execute=False 时只校验，不调用只读执行函数。"""
        with patch(
            "datapilot.tools.sql_retry.execute_readonly_sql",
        ) as execute_mock:
            result = self._run(VALID_SQL, lambda *_args: VALID_SQL)

        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "validated")
        execute_mock.assert_not_called()
        self.assertIsNone(result["query_result"])

    def test_12_execute_true_returns_real_rows(self) -> None:
        """最终校验成功后，execute=True 返回真实 SQLite 查询结果。"""
        result = self._run(
            SYNTAX_ERROR_SQL,
            lambda *_args: VALID_SQL,
            execute=True,
        )

        self.assertTrue(result["success"], result)
        self.assertEqual(result["status"], "executed")
        self.assertEqual(result["query_result"]["row_count"], 2)
        self.assertEqual(result["query_result"]["rows"][0][0], 1)

    def test_13_execution_failure_is_structured(self) -> None:
        """校验成功但底层执行失败时返回 execution_failed。"""
        fake_execution = {
            "success": False,
            "error_type": "SQL_EXECUTION_ERROR",
            "message": "模拟执行失败。",
        }
        with patch(
            "datapilot.tools.sql_retry.execute_readonly_sql",
            return_value=fake_execution,
        ):
            result = self._run(VALID_SQL, lambda *_args: VALID_SQL, execute=True)

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "execution_failed")
        self.assertEqual(result["error_type"], "SQL_EXECUTION_ERROR")
        self.assertIs(result["query_result"], fake_execution)

    def test_14_invalid_arguments(self) -> None:
        """非法重试次数和回调参数返回明确错误。"""
        cases = [
            dict(max_repairs=-1),
            dict(max_repairs=3),
            dict(max_repairs=True),
            dict(repair_callback=None),
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                params = {
                    "initial_sql": UNKNOWN_COLUMN_SQL,
                    "repair_callback": lambda *_args: VALID_SQL,
                    "execute": False,
                    "max_repairs": 2,
                    "config": self.config,
                }
                params.update(overrides)
                result = process_sql_with_repair(**params)
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], "invalid_argument")
                self.assertEqual(result["error_type"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()

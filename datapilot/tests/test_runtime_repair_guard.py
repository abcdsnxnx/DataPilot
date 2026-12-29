# ================================================================
# DataPilot Phase 3B Runtime SQL Repair Guard Tests
# Description: 验证 Extension 跨工具调用时的纠错预算、安全锁定和状态隔离。
# ================================================================

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from datapilot.tools.sql_retry import RuntimeSQLRepairGuard


def _repairable_failure(column: str = "missing_column") -> dict:
    """构造与 validate_sql 一致的字段错误响应。"""
    return {
        "success": False,
        "error_type": "UNKNOWN_COLUMN",
        "message": f"SQL 包含未知字段：{column}",
        "statement_type": None,
        "tables": [],
        "normalized_sql": None,
    }


def _success_result() -> dict:
    """构造与 validate_sql 一致的成功响应。"""
    return {
        "success": True,
        "error_type": None,
        "message": None,
        "statement_type": "SELECT",
        "tables": ["dim_product"],
        "normalized_sql": "SELECT product_id FROM dim_product",
    }


def _security_failure() -> dict:
    """构造与 validate_sql 一致的危险语句拒绝响应。"""
    return {
        "success": False,
        "error_type": "UNSUPPORTED_STATEMENT",
        "message": "仅允许执行只读 SELECT 查询。",
        "statement_type": None,
        "tables": [],
        "normalized_sql": None,
    }


class TestRuntimeSQLRepairGuard(unittest.TestCase):
    """覆盖运行时纠错预算的核心规则。"""

    def test_01_initial_failure_and_two_repairs(self) -> None:
        """初始失败不计数；第二个修正候选仍失败时返回耗尽。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        initial = _repairable_failure("missing_initial")
        candidate_one = _repairable_failure("missing_one")
        candidate_two = _repairable_failure("missing_two")

        self.assertEqual(guard.observe("run-1", initial), initial)
        self.assertEqual(guard.observe("run-1", candidate_one), candidate_one)

        exhausted = guard.observe("run-1", candidate_two)
        self.assertFalse(exhausted["success"])
        self.assertEqual(exhausted["error_type"], "REPAIR_EXHAUSTED")
        self.assertEqual(exhausted["runtime_guard"]["repairs_used"], 2)

    def test_02_exhausted_run_is_blocked_before_next_call(self) -> None:
        """纠错耗尽后，后续调用在真正执行前即被阻止。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        failure = _repairable_failure()
        guard.observe("run-1", failure)
        guard.observe("run-1", failure)
        guard.observe("run-1", failure)

        blocked = guard.precheck("run-1")
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertEqual(blocked["error_type"], "REPAIR_EXHAUSTED")
        self.assertEqual(blocked["runtime_guard"]["reason"], "repair_exhausted")

    def test_03_security_rejection_locks_entire_run(self) -> None:
        """安全拒绝后，即使模型改换合法 SELECT 也不能继续当前 run。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        rejected = guard.observe("run-1", _security_failure())
        self.assertEqual(rejected["error_type"], "UNSUPPORTED_STATEMENT")

        blocked = guard.precheck("run-1")
        self.assertIsNotNone(blocked)
        assert blocked is not None
        self.assertEqual(blocked["error_type"], "RUNTIME_SECURITY_BLOCKED")

        after_valid = guard.observe("run-1", _success_result())
        self.assertFalse(after_valid["success"])
        self.assertEqual(after_valid["error_type"], "RUNTIME_SECURITY_BLOCKED")

    def test_04_success_resets_repair_budget(self) -> None:
        """合法查询成功后清除状态，后续指标可重新获得两次修正预算。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        failure = _repairable_failure()
        guard.observe("run-1", failure)
        guard.observe("run-1", failure)
        self.assertTrue(guard.observe("run-1", _success_result())["success"])

        # 新查询重新以初始失败开始，而不是沿用上一个查询的计数。
        self.assertEqual(guard.observe("run-1", failure), failure)
        self.assertEqual(guard.observe("run-1", failure), failure)
        self.assertEqual(
            guard.observe("run-1", failure)["error_type"],
            "REPAIR_EXHAUSTED",
        )

    def test_05_different_run_ids_are_isolated(self) -> None:
        """一个 run 被锁定不会影响并发或后续的其他 run。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        guard.observe("blocked-run", _security_failure())

        self.assertIsNone(guard.precheck("healthy-run"))
        healthy = guard.observe("healthy-run", _success_result())
        self.assertTrue(healthy["success"])

    def test_06_missing_run_id_preserves_single_call_behavior(self) -> None:
        """宿主未提供 run_id 时不建立跨调用状态，兼容离线直接调用。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        failure = _repairable_failure()
        for run_id in (None, "", "   "):
            with self.subTest(run_id=run_id):
                for _ in range(5):
                    self.assertEqual(guard.observe(run_id, failure), failure)
                self.assertIsNone(guard.precheck(run_id))

    def test_07_unknown_table_is_not_mistaken_for_security_lock(self) -> None:
        """未知表不是安全拒绝，不锁定整个 run，也不计入字段纠错预算。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2)
        unknown_table = {
            "success": False,
            "error_type": "UNKNOWN_TABLE",
            "message": "表不存在或未授权。",
        }
        self.assertEqual(guard.observe("run-1", unknown_table), unknown_table)
        self.assertIsNone(guard.precheck("run-1"))
        self.assertTrue(guard.observe("run-1", _success_result())["success"])

    def test_08_lru_capacity_evicts_old_run_state(self) -> None:
        """状态数量超过上限时淘汰最久未使用的 run，避免内存无限增长。"""
        guard = RuntimeSQLRepairGuard(max_repairs=2, max_tracked_runs=2)
        failure = _repairable_failure()
        guard.observe("run-a", failure)
        guard.observe("run-a", failure)  # 已进入第 1 次修正候选
        guard.observe("run-b", failure)
        guard.observe("run-c", failure)  # run-a 被 LRU 淘汰

        # run-a 的状态已被清除，因此这里的失败重新按“初始失败”处理。
        self.assertEqual(guard.observe("run-a", failure), failure)
        self.assertEqual(len(guard._states), 2)

    def test_09_extension_handlers_enforce_precheck_before_execution(self) -> None:
        """Extension 执行工具在已锁定 run 中不应真正调用底层数据库函数。"""
        from datapilot import extension

        fake_security = {
            "success": False,
            "error_type": "UNSUPPORTED_STATEMENT",
            "message": "仅允许 SELECT。",
        }
        fake_guard = RuntimeSQLRepairGuard(max_repairs=2)

        async def immediate_to_thread(func, /, *args, **kwargs):
            return func(*args, **kwargs)

        def run_without_event_loop(coroutine):
            try:
                coroutine.send(None)
            except StopIteration as exc:
                return exc.value
            coroutine.close()
            raise AssertionError("Extension handler 不应产生未完成的异步等待。")

        context = SimpleNamespace(run_id="handler-run")
        with (
            patch.object(extension, "_RUNTIME_REPAIR_GUARD", fake_guard),
            patch.object(
                extension,
                "execute_readonly_sql",
                return_value=fake_security,
            ) as execute_mock,
            patch.object(
                extension.asyncio,
                "to_thread",
                side_effect=immediate_to_thread,
            ),
        ):
            first = run_without_event_loop(
                extension._execute_handler({"sql": "DELETE FROM fact_sales_order"}, context)
            )
            second = run_without_event_loop(
                extension._execute_handler(
                    {"sql": "SELECT product_id FROM dim_product LIMIT 1"},
                    context,
                )
            )

        self.assertEqual(first["error_type"], "UNSUPPORTED_STATEMENT")
        self.assertEqual(second["error_type"], "RUNTIME_SECURITY_BLOCKED")
        self.assertEqual(execute_mock.call_count, 1)

    def test_10_extension_validate_handler_preserves_none_context(self) -> None:
        """现有离线测试传入 None 上下文时，校验 handler 仍可正常工作。"""
        from datapilot import extension

        async def immediate_to_thread(func, /, *args, **kwargs):
            return func(*args, **kwargs)

        def run_without_event_loop(coroutine):
            try:
                coroutine.send(None)
            except StopIteration as exc:
                return exc.value
            coroutine.close()
            raise AssertionError("Extension handler 不应产生未完成的异步等待。")

        with patch.object(
            extension.asyncio,
            "to_thread",
            side_effect=immediate_to_thread,
        ):
            result = run_without_event_loop(
                extension._validate_handler(
                    {"sql": "SELECT product_id FROM dim_product LIMIT 1"},
                    None,
                )
            )

        self.assertTrue(result["success"])


if __name__ == "__main__":
    unittest.main()

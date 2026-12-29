"""DataPilot 有限次数 SQL 自动纠错编排。

本模块不直接调用大模型，也不替代 SQL 校验或只读执行：

1. 初始 SQL 先经过统一的 ``validate_sql``；
2. 只有语法、解析、未知字段和字段歧义错误允许请求一次修正；
3. 修正候选 SQL 必须重新经过完整校验；
4. 危险语句、多语句和越权访问会立即终止，绝不通过纠错绕过；
5. 初始 SQL 不计入修正次数，最多允许模型修正 2 次。

模型接入层只需提供 ``repair_callback``，把结构化错误交给模型并返回新 SQL。
本模块不关心回调内部如何调用模型，便于离线测试和后续接入现有 Agent。
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from datapilot.tools.config import DataPilotConfig, get_config
from datapilot.tools.query_tool import execute_readonly_sql
from datapilot.tools.sql_validator import validate_sql


MAX_ALLOWED_REPAIRS: Final[int] = 2

# 只对“模型能够依据结构化反馈重新写 SQL”的错误开放纠错。
# 表级越权、未知表和安全拒绝不在其中，避免模型尝试换写法绕过边界。
REPAIRABLE_ERROR_TYPES: Final[frozenset[str]] = frozenset(
    {
        "SQL_SYNTAX_ERROR",
        "SQL_PARSE_ERROR",
        "UNKNOWN_COLUMN",
        "AMBIGUOUS_COLUMN",
    }
)

# 这些错误具有明确安全含义，必须立即停止，不能进入模型修正环节。
SECURITY_STOP_ERROR_TYPES: Final[frozenset[str]] = frozenset(
    {
        "SQL_TOO_LONG",
        "MULTIPLE_STATEMENTS",
        "DANGEROUS_STATEMENT",
        "DANGEROUS_FUNCTION",
        "UNSUPPORTED_STATEMENT",
        "UNAUTHORIZED_TABLE",
        "AUTHORIZATION_DENIED",
    }
)

RepairCallback = Callable[[str, dict[str, Any], int], str | None]


@dataclass
class _RuntimeRepairState:
    """记录单个 Agent run 的 SQL 纠错预算状态。"""

    repairs_used: int = 0
    blocked: bool = False
    block_reason: str | None = None


class RuntimeSQLRepairGuard:
    """在 Extension 的多次工具调用之间强制执行 SQL 纠错预算。

    ``process_sql_with_repair`` 适合由 Python 编排层一次完成“校验—修正—执行”；
    但 DeerFlow Agent 是通过多次工具调用完成同一流程。仅依赖 Skill 提示词无法
    证明运行时一定遵守重试上限，因此由本类按宿主注入的 ``run_id`` 跨调用计数：

    1. 初始错误不计入修正次数；
    2. 初始错误之后，最多再接受 2 个可修正候选；
    3. 第 2 个修正候选仍失败时立即返回 ``REPAIR_EXHAUSTED``；
    4. 任一安全拒绝会锁定当前 run，后续 SQL 校验和执行均被阻止；
    5. 一次成功会让未锁定的 run 恢复正常，允许同一 run 继续查询其他指标。

    状态仅保存在当前 Gateway 进程内存中，并用 LRU 上限控制数量。它不是持久化
    权限系统，也不能替代 SQLite 只读连接、authorizer 和宿主 run 生命周期管理。
    """

    def __init__(
        self,
        *,
        max_repairs: int = MAX_ALLOWED_REPAIRS,
        max_tracked_runs: int = 512,
    ) -> None:
        if (
            isinstance(max_repairs, bool)
            or not isinstance(max_repairs, int)
            or not 0 <= max_repairs <= MAX_ALLOWED_REPAIRS
        ):
            raise ValueError(
                f"max_repairs 必须为 0 到 {MAX_ALLOWED_REPAIRS} 之间的整数"
            )
        if (
            isinstance(max_tracked_runs, bool)
            or not isinstance(max_tracked_runs, int)
            or max_tracked_runs <= 0
        ):
            raise ValueError("max_tracked_runs 必须是大于 0 的整数")

        self.max_repairs = max_repairs
        self.max_tracked_runs = max_tracked_runs
        self._states: OrderedDict[str, _RuntimeRepairState] = OrderedDict()
        self._lock = threading.RLock()

    @staticmethod
    def _synthetic_failure(
        error_type: str,
        message: str,
        *,
        max_repairs: int,
        repairs_used: int,
        reason: str,
    ) -> dict[str, Any]:
        """构造同时兼容校验工具与执行工具的终止错误响应。"""
        return {
            "success": False,
            "error_type": error_type,
            "message": message,
            "statement_type": None,
            "tables": [],
            "normalized_sql": None,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "runtime_guard": {
                "blocked": True,
                "reason": reason,
                "repairs_used": repairs_used,
                "max_repairs": max_repairs,
            },
        }

    def _touch(self, run_id: str, state: _RuntimeRepairState) -> None:
        """更新 LRU 顺序，保证最近使用的 run 不会被过早淘汰。"""
        self._states[run_id] = state
        self._states.move_to_end(run_id)

    def _remember(self, run_id: str, state: _RuntimeRepairState) -> None:
        """写入状态并严格执行 LRU 容量上限。"""
        self._touch(run_id, state)
        while len(self._states) > self.max_tracked_runs:
            self._states.popitem(last=False)

    def _blocked_result(
        self,
        state: _RuntimeRepairState,
    ) -> dict[str, Any] | None:
        """把已终止状态转换为稳定的结构化失败。"""
        if not state.blocked:
            return None
        if state.block_reason == "repair_exhausted":
            return self._synthetic_failure(
                "REPAIR_EXHAUSTED",
                f"当前任务的 SQL 自动修正已达上限（{self.max_repairs} 次），"
                "仍未能通过校验，已终止后续 SQL 尝试。",
                max_repairs=self.max_repairs,
                repairs_used=state.repairs_used,
                reason="repair_exhausted",
            )
        return self._synthetic_failure(
            "RUNTIME_SECURITY_BLOCKED",
            "当前分析任务此前已触发 SQL 安全拒绝，后续 SQL 校验和执行已被阻止。"
            "请结束本次任务，不要继续尝试改写 SQL。",
            max_repairs=self.max_repairs,
            repairs_used=state.repairs_used,
            reason="security_blocked",
        )

    def precheck(self, run_id: str | None) -> dict[str, Any] | None:
        """在调用 SQL 校验或数据库前检查当前 run 是否已被锁定。

        单独的前置检查可以保证“已锁定”的 run 不会先执行查询、再被响应层拒绝。
        """
        active_run_id = run_id.strip() if isinstance(run_id, str) else ""
        if not active_run_id:
            return None

        with self._lock:
            state = self._states.get(active_run_id)
            if state is None:
                return None
            self._states.move_to_end(active_run_id)
            return self._blocked_result(state)

    def observe(
        self,
        run_id: str | None,
        result: Mapping[str, Any],
    ) -> dict[str, Any]:
        """观察一次工具安全校验/查询结果并执行跨调用预算控制。

        当宿主没有提供 ``run_id`` 时保持单次调用行为不变，兼容离线测试和
        非 Agent 调用方。生产 Gateway 会通过 ``ToolContext.run_id`` 注入身份。
        """
        copied_result = dict(result)
        active_run_id = run_id.strip() if isinstance(run_id, str) else ""
        if not active_run_id:
            return copied_result

        with self._lock:
            state = self._states.get(active_run_id)
            if state is not None:
                self._states.move_to_end(active_run_id)

            # 安全拒绝一旦出现，整个 run 都被锁定，防止换一条 SELECT 绕过。
            if state is not None:
                blocked_result = self._blocked_result(state)
                if blocked_result is not None:
                    return blocked_result

            if copied_result.get("success") is True:
                # 合法查询完成或通过校验后清除状态，后续指标可重新获得纠错预算。
                self._states.pop(active_run_id, None)
                return copied_result

            error_type = str(copied_result.get("error_type") or "")
            if error_type in SECURITY_STOP_ERROR_TYPES:
                blocked_state = _RuntimeRepairState(
                    repairs_used=state.repairs_used if state is not None else 0,
                    blocked=True,
                    block_reason="security_rejected",
                )
                self._remember(active_run_id, blocked_state)
                # 第一次安全拒绝保留原生错误，便于 Agent 理解拒绝原因。
                return copied_result

            if error_type not in REPAIRABLE_ERROR_TYPES:
                # 非可修复错误不属于 SQL 语法纠错预算；保持原响应，不扩大权限。
                return copied_result

            if state is None:
                # 初始 SQL 失败不计入修正次数。
                if self.max_repairs == 0:
                    state = _RuntimeRepairState(
                        repairs_used=0,
                        blocked=True,
                        block_reason="repair_exhausted",
                    )
                    self._remember(active_run_id, state)
                    return self._synthetic_failure(
                        "REPAIR_EXHAUSTED",
                        "当前任务不允许 SQL 自动修正，初始 SQL 校验失败后已终止。",
                        max_repairs=self.max_repairs,
                        repairs_used=0,
                        reason="repair_exhausted",
                    )
                self._remember(active_run_id, _RuntimeRepairState())
                return copied_result

            if state.repairs_used >= self.max_repairs:
                state.blocked = True
                state.block_reason = "repair_exhausted"
                self._touch(active_run_id, state)
                return self._synthetic_failure(
                    "REPAIR_EXHAUSTED",
                    f"当前任务的 SQL 自动修正已达上限（{self.max_repairs} 次），"
                    "仍未能通过校验，已终止后续 SQL 尝试。",
                    max_repairs=self.max_repairs,
                    repairs_used=state.repairs_used,
                    reason="repair_exhausted",
                )

            # 到达这里的失败是新一次修正候选；初始失败已在 state 创建时排除。
            state.repairs_used += 1
            if state.repairs_used >= self.max_repairs:
                state.blocked = True
                state.block_reason = "repair_exhausted"
                self._touch(active_run_id, state)
                return self._synthetic_failure(
                    "REPAIR_EXHAUSTED",
                    f"当前任务的 SQL 自动修正已达上限（{self.max_repairs} 次），"
                    "仍未能通过校验，已终止后续 SQL 尝试。",
                    max_repairs=self.max_repairs,
                    repairs_used=state.repairs_used,
                    reason="repair_exhausted",
                )

            self._touch(active_run_id, state)
            return copied_result


def _normalize_for_loop_check(sql: str) -> str:
    """生成只用于重复检测的轻量指纹，不改变实际执行 SQL。"""
    compact = re.sub(r"\s+", " ", sql.strip()).strip(";").strip()
    return compact.lower()


def _base_result(
    *,
    initial_sql: str,
    final_sql: str,
    max_repairs: int,
) -> dict[str, Any]:
    """构造各终态共享的结果字段，保持返回结构稳定。"""
    return {
        "success": False,
        "status": "validation_failed",
        "error_type": None,
        "message": None,
        "initial_sql": initial_sql,
        "final_sql": final_sql,
        "repairs_attempted": 0,
        "max_repairs": max_repairs,
        "repair_allowed": False,
        "attempts": [],
        "validation": None,
        "query_result": None,
    }


def _finalize_validation_success(
    result: dict[str, Any],
    *,
    final_sql: str,
    validation: dict[str, Any],
    execute: bool,
    config: DataPilotConfig,
) -> dict[str, Any]:
    """在最终 SQL 校验通过后，按需执行只读查询并返回终态。"""
    result["final_sql"] = final_sql
    result["validation"] = validation
    result["error_type"] = None
    result["message"] = None

    if not execute:
        result["success"] = True
        result["status"] = "validated"
        return result

    query_result = execute_readonly_sql(final_sql, config=config)
    result["query_result"] = query_result
    if query_result.get("success"):
        result["success"] = True
        result["status"] = "executed"
    else:
        result["success"] = False
        result["status"] = "execution_failed"
        result["error_type"] = query_result.get("error_type")
        result["message"] = query_result.get("message")
    return result


def process_sql_with_repair(
    initial_sql: str,
    repair_callback: RepairCallback,
    *,
    execute: bool = False,
    max_repairs: int = MAX_ALLOWED_REPAIRS,
    config: DataPilotConfig | None = None,
) -> dict[str, Any]:
    """校验 SQL，并在允许的错误类型上执行最多两次模型修正。

    参数:
        initial_sql: 模型首次生成的 SQL。
        repair_callback: 接收 ``(当前 SQL, 校验失败结果, 第几次修正)`` 的回调；
            回调应由模型接入层把结构化错误反馈给模型，并返回新 SQL，
            或返回 ``None`` 表示模型无法继续修正。
        execute: 最终校验成功时是否调用 ``execute_readonly_sql``。
        max_repairs: 允许的修正次数，只能为 0、1 或 2；初始 SQL 不计入次数。
        config: 受控 DataPilot 配置，公共调用默认使用 ``get_config()``。

    返回:
        包含最终状态、错误类型、每次尝试的校验结果和可选查询结果的字典。
    """
    active_config = config or get_config()

    if (
        isinstance(max_repairs, bool)
        or not isinstance(max_repairs, int)
        or not 0 <= max_repairs <= MAX_ALLOWED_REPAIRS
    ):
        return {
            "success": False,
            "status": "invalid_argument",
            "error_type": "INVALID_ARGUMENT",
            "message": (
                f"max_repairs 必须为 0 到 {MAX_ALLOWED_REPAIRS} 之间的整数，"
                "初始 SQL 不计入修正次数。"
            ),
            "initial_sql": initial_sql if isinstance(initial_sql, str) else None,
            "final_sql": None,
            "repairs_attempted": 0,
            "max_repairs": max_repairs,
            "repair_allowed": False,
            "attempts": [],
            "validation": None,
            "query_result": None,
        }

    if not callable(repair_callback):
        return {
            "success": False,
            "status": "invalid_argument",
            "error_type": "INVALID_ARGUMENT",
            "message": "repair_callback 必须是可调用对象。",
            "initial_sql": initial_sql if isinstance(initial_sql, str) else None,
            "final_sql": None,
            "repairs_attempted": 0,
            "max_repairs": max_repairs,
            "repair_allowed": False,
            "attempts": [],
            "validation": None,
            "query_result": None,
        }

    current_sql: str = initial_sql
    current_validation = validate_sql(current_sql, config=active_config)
    result = _base_result(
        initial_sql=initial_sql if isinstance(initial_sql, str) else "",
        final_sql=current_sql if isinstance(current_sql, str) else "",
        max_repairs=max_repairs,
    )
    result["initial_sql"] = initial_sql if isinstance(initial_sql, str) else None
    result["validation"] = current_validation
    result["attempts"].append(
        {
            "attempt": 0,
            "source": "initial",
            "sql": current_sql if isinstance(current_sql, str) else None,
            "validation": current_validation,
        }
    )

    seen_sql: set[str] = set()
    if isinstance(current_sql, str):
        seen_sql.add(_normalize_for_loop_check(current_sql))

    repairs_used = 0

    while not current_validation.get("success"):
        error_type = str(current_validation.get("error_type") or "")
        current_validation_message = str(
            current_validation.get("message") or "SQL 校验失败。"
        )
        result["error_type"] = error_type or "SQL_VALIDATION_ERROR"
        result["message"] = current_validation_message
        result["repair_allowed"] = error_type in REPAIRABLE_ERROR_TYPES

        # 安全策略拒绝或不可修正错误必须在第一次就停下。
        if error_type not in REPAIRABLE_ERROR_TYPES:
            if error_type in SECURITY_STOP_ERROR_TYPES:
                result["status"] = "security_rejected"
                result["message"] = (
                    "安全校验拒绝该 SQL，已终止自动纠错且不允许模型改写绕过："
                    f"{current_validation_message}"
                )
            else:
                result["status"] = "validation_failed"
            result["repairs_attempted"] = repairs_used
            return result

        if repairs_used >= max_repairs:
            result["status"] = "repair_exhausted"
            result["message"] = (
                f"SQL 自动纠错已达上限（{max_repairs} 次），仍未通过校验："
                f"{current_validation_message}"
            )
            result["repairs_attempted"] = repairs_used
            return result

        repairs_used += 1
        # 回调收到的是统一校验器的完整结构化失败结果，而不是异常文本。
        repair_feedback = dict(current_validation)
        try:
            candidate_sql = repair_callback(
                current_sql,
                repair_feedback,
                repairs_used,
            )
        except Exception:
            # 不向 Agent 暴露回调异常中的本机路径、密钥或堆栈细节。
            result["status"] = "repair_callback_error"
            result["error_type"] = "REPAIR_CALLBACK_ERROR"
            result["message"] = "模型修正回调执行失败，已停止 SQL 自动纠错。"
            result["repairs_attempted"] = repairs_used
            return result

        if candidate_sql is None:
            result["status"] = "repair_aborted"
            result["error_type"] = "REPAIR_ABORTED"
            result["message"] = "模型未提供修正后的 SQL，已停止自动纠错。"
            result["repairs_attempted"] = repairs_used
            return result

        if not isinstance(candidate_sql, str) or not candidate_sql.strip():
            result["status"] = "invalid_repair_candidate"
            result["error_type"] = "INVALID_REPAIR_CANDIDATE"
            result["message"] = "模型修正结果必须是 SQL 字符串且不能为空。"
            result["repairs_attempted"] = repairs_used
            return result

        candidate_fingerprint = _normalize_for_loop_check(candidate_sql)
        if candidate_fingerprint in seen_sql:
            result["status"] = "repair_loop_detected"
            result["error_type"] = "REPAIR_LOOP_DETECTED"
            result["message"] = "模型返回了重复 SQL，已停止自动纠错以避免循环。"
            result["repairs_attempted"] = repairs_used
            return result
        seen_sql.add(candidate_fingerprint)

        # 每次模型修正后都必须重新执行完整安全校验；不能复用旧结果。
        current_sql = candidate_sql
        current_validation = validate_sql(current_sql, config=active_config)
        result["final_sql"] = current_sql
        result["validation"] = current_validation
        result["attempts"].append(
            {
                "attempt": repairs_used,
                "source": "repair",
                "sql": current_sql,
                "validation": current_validation,
            }
        )

    result["repairs_attempted"] = repairs_used
    return _finalize_validation_success(
        result,
        final_sql=current_sql,
        validation=current_validation,
        execute=execute,
        config=active_config,
    )


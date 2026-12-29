"""SQLite 只读 SQL 执行工具。

安全边界由多层机制组成：
- 执行前调用统一的 SQLGlot AST 校验；
- SQLite URI 使用 ``mode=ro``；
- 设置 ``PRAGMA query_only = ON``；
- SQLite authorizer 只允许 SELECT/READ/FUNCTION/RECURSIVE；
- progress handler 实现查询超时；
- 限制返回行数、单字段长度和结果序列化大小。

注意：本模块实现的是数据库只读保护，不等同于完整的进程级文件系统沙箱。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from langchain_core.tools import StructuredTool

from datapilot.tools.audit import append_audit_record
from datapilot.tools.config import DANGEROUS_FUNCTIONS, DataPilotConfig, get_config
from datapilot.tools.sql_validator import validate_sql


_WINDOWS_ABSOLUTE_PATH = re.compile(r"[A-Za-z]:\\[^\r\n'\"<>|]+")
_UNIX_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])/(?:[^\s'\"<>|]+/)*[^\s'\"<>|]+")
_FILE_URI = re.compile(r"file://[^\s'\"<>|]+", re.IGNORECASE)


def _failure_result(
    error_type: str,
    message: str,
    *,
    duration_ms: float,
    config: DataPilotConfig,
) -> dict[str, Any]:
    """构造稳定的执行失败响应。"""
    return {
        "success": False,
        "error_type": error_type,
        "message": message,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "max_rows": config.max_rows,
        "truncated": False,
        "truncation_reasons": [],
        "duration_ms": round(max(duration_ms, 0.0), 3),
    }


def _sanitize_error_message(
    message: str,
    config: DataPilotConfig,
    max_length: int = 240,
) -> str:
    """移除数据库异常中的本地路径，避免向 Agent 泄露环境信息。"""
    text = " ".join(str(message).splitlines())
    text = text.replace(str(config.database_path), "<database>")
    try:
        text = text.replace(str(config.database_path.resolve()), "<database>")
    except OSError:
        pass
    text = _FILE_URI.sub("<path>", text)
    text = _WINDOWS_ABSOLUTE_PATH.sub("<path>", text)
    text = _UNIX_ABSOLUTE_PATH.sub("<path>", text)
    return text[:max_length]


def _sqlite_constant(name: str, default: int) -> int:
    """读取 Python sqlite3 暴露的常量，兼容不同 Python 小版本。"""
    value = getattr(sqlite3, name, default)
    return int(value)


def _apply_sqlite_limits(
    connection: sqlite3.Connection,
    config: DataPilotConfig,
) -> None:
    """在 SQLite 引擎层设置长度、SQL 长度和附加数据库限制。"""
    setlimit = getattr(connection, "setlimit", None)
    if setlimit is None:
        return

    limits = (
        ("SQLITE_LIMIT_LENGTH", config.max_sqlite_value_bytes),
        ("SQLITE_LIMIT_SQL_LENGTH", config.max_sql_length),
        ("SQLITE_LIMIT_ATTACHED", 0),
    )
    for constant_name, limit_value in limits:
        constant = getattr(sqlite3, constant_name, None)
        if constant is None:
            continue
        try:
            setlimit(constant, limit_value)
        except (sqlite3.Error, ValueError, OverflowError):
            # 设置失败时不扩大权限；查询仍受其他层保护。
            continue


def _build_authorizer(
    config: DataPilotConfig,
) -> Callable[[int, str | None, str | None, str | None, str | None], int]:
    """构建 SQLite authorizer，仅允许白名单表上的只读操作。"""
    allowed_tables = config.effective_allowed_tables()
    sqlite_ok = _sqlite_constant("SQLITE_OK", 0)
    sqlite_deny = _sqlite_constant("SQLITE_DENY", 1)
    sqlite_select = _sqlite_constant("SQLITE_SELECT", 21)
    sqlite_read = _sqlite_constant("SQLITE_READ", 20)
    sqlite_function = _sqlite_constant("SQLITE_FUNCTION", 31)
    sqlite_recursive = _sqlite_constant("SQLITE_RECURSIVE", 33)

    def authorizer(
        action: int,
        arg1: str | None,
        arg2: str | None,
        database_name: str | None,
        _source: str | None,
    ) -> int:
        if action in {sqlite_select, sqlite_recursive}:
            return sqlite_ok

        if action == sqlite_read:
            table_name = str(arg1 or "").lower()
            # CTE 不是物理表：SQLite authorizer 对 CTE 的 READ 事件会把
            # database_name 设为 None。CTE 内部真正读取的物理表仍会产生
            # database_name="main" 的 READ 事件，并继续接受白名单校验。
            if database_name is None:
                return sqlite_ok

            db_name = str(database_name).lower()
            if db_name == "main" and table_name in allowed_tables:
                return sqlite_ok
            return sqlite_deny

        if action == sqlite_function:
            # 不同 SQLite 版本可能把函数名放在 arg1 或 arg2。
            function_names = {
                str(value).lower()
                for value in (arg1, arg2)
                if value is not None
            }
            if function_names & DANGEROUS_FUNCTIONS:
                return sqlite_deny
            if any("load_extension" in name for name in function_names):
                return sqlite_deny
            return sqlite_ok

        # INSERT/UPDATE/DELETE/DDL/PRAGMA/ATTACH/DETACH/事务控制等全部拒绝。
        return sqlite_deny

    return authorizer


def _open_readonly_connection(
    config: DataPilotConfig,
) -> sqlite3.Connection:
    """以 SQLite URI 只读模式打开受控数据库。"""
    uri = f"{config.database_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(
        uri,
        uri=True,
        timeout=min(config.query_timeout_seconds, 5.0),
    )


def _convert_cell(
    value: Any,
    config: DataPilotConfig,
) -> tuple[Any, bool]:
    """把 SQLite 值转换成可安全 JSON 序列化的值，并标记是否截断。"""
    if value is None or isinstance(value, (int, bool)):
        return value, False

    if isinstance(value, float):
        if math.isfinite(value):
            return value, False
        if math.isnan(value):
            return "NaN", False
        return ("Infinity" if value > 0 else "-Infinity"), False

    if isinstance(value, bytes):
        max_bytes = max(1, config.max_cell_chars // 2)
        truncated = len(value) > max_bytes
        preview = "0x" + value[:max_bytes].hex()
        if truncated:
            preview += "...[truncated]"
        return preview, truncated

    text = str(value)
    if len(text) > config.max_cell_chars:
        return text[: config.max_cell_chars] + "...[truncated]", True
    return text, False


def _build_limited_rows(
    raw_rows: list[tuple[Any, ...]],
    config: DataPilotConfig,
    *,
    row_limit_reached: bool,
) -> tuple[list[list[Any]], bool, list[str]]:
    """转换查询结果，并同时执行字段长度与结果序列化大小限制。"""
    converted_rows: list[list[Any]] = []
    cell_truncated = False

    for raw_row in raw_rows:
        converted_row: list[Any] = []
        for value in raw_row:
            converted, was_truncated = _convert_cell(value, config)
            converted_row.append(converted)
            cell_truncated = cell_truncated or was_truncated
        converted_rows.append(converted_row)

    reasons: list[str] = []
    if row_limit_reached:
        reasons.append("row_limit")
    if cell_truncated:
        reasons.append("cell_value_limit")

    # 逐行加入并检查 UTF-8 JSON 字节数，保证返回结果不会超过插件 64 KiB 上限。
    limited_rows: list[list[Any]] = []
    for row in converted_rows:
        candidate_rows = [*limited_rows, row]
        candidate_payload = {
            "success": True,
            "error_type": None,
            "message": None,
            "columns": [],
            "rows": candidate_rows,
            "row_count": len(candidate_rows),
            "max_rows": config.max_rows,
            "truncated": True,
            "truncation_reasons": [*reasons, "result_size_limit"],
            "duration_ms": 0.0,
        }
        encoded_size = len(
            json.dumps(
                candidate_payload,
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        )
        if encoded_size > config.max_result_bytes:
            reasons.append("result_size_limit")
            break
        limited_rows.append(row)

    return limited_rows, bool(reasons), list(dict.fromkeys(reasons))


def _execute_readonly_sql_internal(
    sql: str,
    config: DataPilotConfig,
) -> dict[str, Any]:
    """内部执行函数；即使被直接调用，也会先执行完整 SQL 安全校验。"""
    started_at = time.perf_counter()
    validation = validate_sql(sql, config=config)
    if not validation["success"]:
        return _failure_result(
            str(validation["error_type"]),
            str(validation["message"]),
            duration_ms=(time.perf_counter() - started_at) * 1000,
            config=config,
        )

    if not config.database_path.is_file():
        return _failure_result(
            "DATABASE_UNAVAILABLE",
            "演示数据库不存在或当前不可用。",
            duration_ms=(time.perf_counter() - started_at) * 1000,
            config=config,
        )

    connection: sqlite3.Connection | None = None
    timed_out = False
    try:
        connection = _open_readonly_connection(config)
        _apply_sqlite_limits(connection, config)

        # 第一层只读保护：即使后续校验出现遗漏，SQLite 也拒绝写操作。
        connection.execute("PRAGMA query_only = ON")

        # 第二层只读保护：限制可读表、函数和所有写/DDL 操作。
        connection.set_authorizer(_build_authorizer(config))

        deadline = time.monotonic() + config.query_timeout_seconds

        def progress_handler() -> int:
            nonlocal timed_out
            if time.monotonic() >= deadline:
                timed_out = True
                return 1
            return 0

        connection.set_progress_handler(
            progress_handler,
            config.progress_handler_interval,
        )

        cursor = connection.execute(sql)
        columns = [str(description[0]) for description in (cursor.description or [])]
        raw_rows = cursor.fetchmany(config.max_rows + 1)
        row_limit_reached = len(raw_rows) > config.max_rows
        if row_limit_reached:
            raw_rows = raw_rows[: config.max_rows]

        rows, truncated, reasons = _build_limited_rows(
            raw_rows,
            config,
            row_limit_reached=row_limit_reached,
        )
        duration_ms = (time.perf_counter() - started_at) * 1000
        return {
            "success": True,
            "error_type": None,
            "message": None,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "max_rows": config.max_rows,
            "truncated": truncated,
            "truncation_reasons": reasons,
            "duration_ms": round(duration_ms, 3),
        }
    except sqlite3.DatabaseError as exc:
        duration_ms = (time.perf_counter() - started_at) * 1000
        raw_message = str(exc)
        lower_message = raw_message.lower()

        if timed_out or "interrupted" in lower_message:
            return _failure_result(
                "QUERY_TIMEOUT",
                f"查询超过 {config.query_timeout_seconds:g} 秒限制，已终止。",
                duration_ms=duration_ms,
                config=config,
            )
        if "not authorized" in lower_message or "prohibited" in lower_message:
            return _failure_result(
                "AUTHORIZATION_DENIED",
                "SQLite 只读授权层拒绝了该操作。",
                duration_ms=duration_ms,
                config=config,
            )
        if "one statement at a time" in lower_message:
            return _failure_result(
                "MULTIPLE_STATEMENTS",
                "每次只允许执行一条 SQL 语句。",
                duration_ms=duration_ms,
                config=config,
            )

        safe_message = _sanitize_error_message(raw_message, config)
        return _failure_result(
            "SQL_EXECUTION_ERROR",
            f"SQL 执行失败：{safe_message}" if safe_message else "SQL 执行失败。",
            duration_ms=duration_ms,
            config=config,
        )
    except sqlite3.Error:
        return _failure_result(
            "SQL_EXECUTION_ERROR",
            "SQL 执行失败，请检查查询语义后重试。",
            duration_ms=(time.perf_counter() - started_at) * 1000,
            config=config,
        )
    except Exception:
        return _failure_result(
            "QUERY_TOOL_ERROR",
            "查询工具执行失败，请稍后重试。",
            duration_ms=(time.perf_counter() - started_at) * 1000,
            config=config,
        )
    finally:
        if connection is not None:
            try:
                connection.set_progress_handler(None, 0)
            except sqlite3.Error:
                pass
            try:
                connection.set_authorizer(None)
            except sqlite3.Error:
                pass
            connection.close()


def execute_readonly_sql(
    sql: str,
    config: DataPilotConfig | None = None,
) -> dict[str, Any]:
    """安全执行一条只读 SELECT SQL，并返回结构化结果。"""
    active_config = config or get_config()
    started_at = time.perf_counter()
    result = _execute_readonly_sql_internal(sql, active_config)

    # 执行函数内部已经记录了 validate_sql；这里再记录一次实际执行结果。
    append_audit_record(
        active_config,
        tool="execute_readonly_sql",
        sql=sql if isinstance(sql, str) else None,
        status=(
            "success"
            if result["success"]
            else "timeout"
            if result["error_type"] == "QUERY_TIMEOUT"
            else "rejected"
        ),
        duration_ms=(time.perf_counter() - started_at) * 1000,
        row_count=int(result.get("row_count", 0)),
        error_type=result.get("error_type"),
        error_message=result.get("message"),
        extra={
            "truncated": bool(result.get("truncated", False)),
            "truncation_reasons": result.get("truncation_reasons", []),
        },
    )
    return result


def _execute_readonly_sql_for_tool(sql: str) -> str:
    """LangChain Tool 的适配函数，只接受 SQL 文本。"""
    result = execute_readonly_sql(sql)
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


execute_readonly_sql_tool = StructuredTool.from_function(
    func=_execute_readonly_sql_for_tool,
    name="execute_readonly_sql",
    description=(
        "在多层只读保护下执行一条 SQLite SELECT 查询。工具会先执行 AST 安全校验，"
        "默认最多返回 100 行、超时 5 秒；禁止写入、DDL、多语句、内部表和危险函数。"
        "调用前建议先通过 get_database_schema 了解字段。"
    ),
)


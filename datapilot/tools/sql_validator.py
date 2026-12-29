"""基于 SQLGlot AST 的只读 SQL 安全校验。

校验器不依赖简单字符串匹配，而是完成以下步骤：
1. 解析 SQLite 方言 SQL，确认只有一条语句；
2. 确认顶层是 SELECT 查询；
3. 递归拒绝危险语句节点和危险函数；
4. 使用 SQLGlot 作用域分析识别物理表，过滤 CTE 名称；
5. 使用 qualify 校验表别名、子查询、CTE 中的未知字段；
6. 只允许受控白名单中的业务表。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import sqlglot
from langchain_core.tools import StructuredTool
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from datapilot.tools.audit import append_audit_record
from datapilot.tools.config import DANGEROUS_FUNCTIONS, DataPilotConfig, get_config
from datapilot.tools.schema_tool import load_allowed_schema


_WINDOWS_ABSOLUTE_PATH = re.compile(r"[A-Za-z]:\\[^\r\n'\"<>|]+")
_UNIX_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])/(?:[^\s'\"<>|]+/)*[^\s'\"<>|]+")
_FILE_URI = re.compile(r"file://[^\s'\"<>|]+", re.IGNORECASE)

# 顶层仍必须是只读查询；允许 UNION/INTERSECT/EXCEPT 查询本身。
_QUERY_ROOTS: tuple[type[exp.Expression], ...] = tuple(
    cls
    for cls in (
        getattr(exp, "Select", None),
        getattr(exp, "Union", None),
        getattr(exp, "Intersect", None),
        getattr(exp, "Except", None),
    )
    if cls is not None
)

_FORBIDDEN_NODE_NAMES = frozenset(
    {
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Alter",
        "Create",
        "Attach",
        "Detach",
        "Pragma",
        "Transaction",
        "Commit",
        "Rollback",
        "Command",
        "Analyze",
        "Merge",
        "TruncateTable",
        "Grant",
        "Revoke",
        "Set",
        "Use",
        "Copy",
        "LoadData",
        "Lock",
        "Unlock",
    }
)


def _sanitize_message(message: str, max_length: int = 300) -> str:
    """移除错误消息中可能出现的本地绝对路径。"""
    text = " ".join(str(message).splitlines())
    text = _FILE_URI.sub("<path>", text)
    text = _WINDOWS_ABSOLUTE_PATH.sub("<path>", text)
    text = _UNIX_ABSOLUTE_PATH.sub("<path>", text)
    return text[:max_length]


def _failure(
    error_type: str,
    message: str,
    *,
    tables: list[str] | None = None,
) -> dict[str, Any]:
    """构造稳定的校验失败响应。"""
    return {
        "success": False,
        "error_type": error_type,
        "message": message,
        "statement_type": None,
        "tables": tables or [],
        "normalized_sql": None,
    }


def _success(
    *,
    tables: list[str],
    normalized_sql: str | None,
) -> dict[str, Any]:
    """构造稳定的校验成功响应。"""
    return {
        "success": True,
        "error_type": None,
        "message": None,
        "statement_type": "SELECT",
        "tables": tables,
        "normalized_sql": normalized_sql,
    }


def _parse_single_statement(
    sql: str,
    config: DataPilotConfig,
) -> tuple[exp.Expression | None, dict[str, Any] | None]:
    """解析 SQL 并确认只存在一条非空语句。"""
    if not isinstance(sql, str):
        return None, _failure("INVALID_ARGUMENT", "sql 必须是字符串。")
    if not sql.strip():
        return None, _failure("EMPTY_SQL", "SQL 不能为空。")
    if len(sql) > config.max_sql_length:
        return None, _failure(
            "SQL_TOO_LONG",
            f"SQL 长度超过限制（最多 {config.max_sql_length} 个字符）。",
        )

    try:
        parsed = sqlglot.parse(sql, read="sqlite")
    except ParseError as exc:
        message = _sanitize_message(str(exc))
        return None, _failure(
            "SQL_SYNTAX_ERROR",
            f"SQL 语法错误：{message}" if message else "SQL 语法错误。",
        )
    except Exception:
        return None, _failure("SQL_PARSE_ERROR", "SQL 解析失败，请检查输入。")

    # SQLGlot 会把尾部分号后的注释解析成 Semicolon 节点；它不是新语句。
    statements = [
        node
        for node in parsed
        if node is not None and not isinstance(node, exp.Semicolon)
    ]
    if not statements:
        return None, _failure("EMPTY_SQL", "SQL 不能为空或只包含注释。")
    if len(statements) != 1:
        return None, _failure(
            "MULTIPLE_STATEMENTS",
            "每次只允许执行一条 SQL 语句，禁止多语句和分号注入。",
        )

    return statements[0], None


def _function_name(node: exp.Func) -> str:
    """提取 SQLGlot 函数节点的规范名称。"""
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    try:
        return str(node.sql_name()).lower()
    except Exception:
        return type(node).__name__.lower()


def _check_dangerous_nodes_and_functions(
    statement: exp.Expression,
) -> dict[str, Any] | None:
    """递归检查 DML/DDL、事务控制、PRAGMA 与危险函数。"""
    for node in statement.walk():
        node_name = type(node).__name__
        if node_name in _FORBIDDEN_NODE_NAMES:
            return _failure(
                "DANGEROUS_STATEMENT",
                f"禁止执行 {node_name} 等非只读或危险操作。",
            )

        if isinstance(node, exp.Func):
            function_name = _function_name(node)
            if function_name in DANGEROUS_FUNCTIONS or "load_extension" in function_name:
                return _failure(
                    "DANGEROUS_FUNCTION",
                    f"禁止调用危险函数：{function_name}。",
                )
    return None


def _check_query_structure(statement: exp.Expression) -> dict[str, Any] | None:
    """拒绝 SQLGlot 能宽容解析、但 SQLite 实际不合法的空投影查询。

    例如 ``SELECT FROM dim_product`` 会被 SQLGlot 解析成投影为空的
    ``Select`` 节点，而不是抛出 ParseError；执行前必须显式拦截，
    否则会把语法错误推迟到 SQLite 执行阶段。
    """
    for node in statement.walk():
        if isinstance(node, exp.Select) and not node.expressions:
            return _failure(
                "SQL_SYNTAX_ERROR",
                "SQL 语法错误：SELECT 缺少要查询的字段或表达式。",
            )
    return None


def _extract_physical_tables(
    statement: exp.Expression,
    config: DataPilotConfig,
    actual_table_names: dict[str, str],
) -> tuple[list[str] | None, dict[str, Any] | None]:
    """使用 SQLGlot 作用域分析提取并校验物理表。

    CTE 引用出现在 ``scope.cte_sources`` 中，不作为物理表处理；
    CTE 内部真正访问的物理表仍会被递归作用域检查。
    """
    allowed = config.effective_allowed_tables()
    hidden = config.hidden_tables | frozenset({"sys_user", "task_execution_log"})
    physical_tables: set[str] = set()

    try:
        scopes = list(traverse_scope(statement))
    except Exception:
        return None, _failure(
            "SQL_VALIDATION_ERROR",
            "无法解析 SQL 的表作用域，已拒绝执行。",
        )

    for scope in scopes:
        cte_names = {str(name).lower() for name in scope.cte_sources}
        for table in scope.tables:
            if not isinstance(table, exp.Table):
                continue

            table_name = str(table.name or "")
            table_lower = table_name.lower()
            if not table_lower or table_lower in cte_names:
                continue

            database_name = str(table.db or "").lower()
            catalog_name = str(table.catalog or "").lower()
            if (database_name and database_name != "main") or (
                catalog_name and catalog_name != "main"
            ):
                return None, _failure(
                    "UNAUTHORIZED_TABLE",
                    "只允许访问主数据库中的受控业务表。",
                )

            if (
                table_lower in hidden
                or table_lower in config.hidden_tables
                or table_lower.startswith("sqlite_")
            ):
                return None, _failure(
                    "UNAUTHORIZED_TABLE",
                    f"禁止访问内部或未授权表：{table_name}。",
                )

            if table_lower not in allowed or table_lower not in actual_table_names:
                return None, _failure(
                    "UNKNOWN_TABLE",
                    f"表不存在或未授权：{table_name}。请先调用 get_database_schema。",
                )

            physical_tables.add(actual_table_names[table_lower])

    return sorted(physical_tables), None


def _validate_columns(
    statement: exp.Expression,
    snapshot: dict[str, Any],
) -> tuple[str | None, dict[str, Any] | None]:
    """使用 SQLGlot qualify 校验字段、别名、CTE 和子查询作用域。"""
    schema: dict[str, dict[str, str]] = {}
    for table in snapshot["tables"]:
        schema[table["name"].lower()] = {
            column["name"].lower(): column["type"] or "TEXT"
            for column in table["columns"]
        }

    try:
        qualified = qualify(
            statement.copy(),
            schema=schema,
            dialect="sqlite",
            validate_qualify_columns=True,
            quote_identifiers=False,
            identify=False,
        )
    except OptimizeError as exc:
        raw_message = str(exc)
        lower_message = raw_message.lower()
        if "unknown column" in lower_message or "could not be resolved" in lower_message:
            return None, _failure(
                "UNKNOWN_COLUMN",
                f"SQL 包含未知字段或无法解析的字段：{_sanitize_message(raw_message)}",
            )
        if "unknown table" in lower_message:
            return None, _failure(
                "UNKNOWN_TABLE",
                f"SQL 引用了未知表：{_sanitize_message(raw_message)}",
            )
        if "ambiguous" in lower_message:
            return None, _failure(
                "AMBIGUOUS_COLUMN",
                f"SQL 字段存在歧义，请使用表别名限定：{_sanitize_message(raw_message)}",
            )
        return None, _failure(
            "SQL_VALIDATION_ERROR",
            f"SQL 字段或作用域校验失败：{_sanitize_message(raw_message)}",
        )
    except Exception:
        return None, _failure(
            "SQL_VALIDATION_ERROR",
            "SQL 字段或作用域校验失败，已拒绝执行。",
        )

    return qualified.sql(dialect="sqlite"), None


def _validate_sql_core(
    sql: str,
    config: DataPilotConfig,
) -> dict[str, Any]:
    """执行完整校验逻辑，不负责审计日志写入。"""
    statement, parse_error = _parse_single_statement(sql, config)
    if parse_error is not None:
        return parse_error
    assert statement is not None

    if not isinstance(statement, _QUERY_ROOTS):
        return _failure(
            "UNSUPPORTED_STATEMENT",
            "仅允许执行只读 SELECT 查询。",
        )

    structure_error = _check_query_structure(statement)
    if structure_error is not None:
        return structure_error

    dangerous_error = _check_dangerous_nodes_and_functions(statement)
    if dangerous_error is not None:
        return dangerous_error

    snapshot = load_allowed_schema(config)
    if not snapshot["success"]:
        return _failure(snapshot["error_type"], snapshot["message"])

    actual_table_names = {
        table["name"].lower(): table["name"] for table in snapshot["tables"]
    }
    physical_tables, table_error = _extract_physical_tables(
        statement, config, actual_table_names
    )
    if table_error is not None:
        return table_error

    normalized_sql, column_error = _validate_columns(statement, snapshot)
    if column_error is not None:
        return column_error

    return _success(
        tables=physical_tables or [],
        normalized_sql=normalized_sql,
    )


def validate_sql(
    sql: str,
    config: DataPilotConfig | None = None,
) -> dict[str, Any]:
    """校验 SQL 是否安全、只读且只访问允许的数据库对象。"""
    active_config = config or get_config()
    started_at = time.perf_counter()
    result = _validate_sql_core(sql, active_config)
    duration_ms = (time.perf_counter() - started_at) * 1000

    append_audit_record(
        active_config,
        tool="validate_sql",
        sql=sql if isinstance(sql, str) else None,
        status="success" if result["success"] else "rejected",
        duration_ms=duration_ms,
        error_type=result["error_type"],
        error_message=result["message"],
    )
    return result


def _validate_sql_for_tool(sql: str) -> str:
    """LangChain Tool 的适配函数，只接受 SQL 文本。"""
    result = validate_sql(sql)
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


validate_sql_tool = StructuredTool.from_function(
    func=_validate_sql_for_tool,
    name="validate_sql",
    description=(
        "校验待执行的 SQLite SQL 是否只读且安全。仅允许单条 SELECT，"
        "拒绝 DML/DDL、多语句、PRAGMA、ATTACH、危险函数、未授权表或未知字段。"
        "在执行 SQL 前调用，或直接使用 execute_readonly_sql（其内部会再次校验）。"
    ),
)


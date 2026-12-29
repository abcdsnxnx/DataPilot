"""从 SQLite 元数据读取 DataPilot 允许访问的数据库 Schema。"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from langchain_core.tools import StructuredTool

from datapilot.tools.audit import append_audit_record
from datapilot.tools.config import (
    PUBLIC_TABLE_NAMES,
    DataPilotConfig,
    get_config,
)


def _failure(error_type: str, message: str) -> dict[str, Any]:
    """构造稳定的失败响应。"""
    return {
        "success": False,
        "error_type": error_type,
        "message": message,
        "tables": [],
        "relationships": [],
        "text": "",
    }


def _quote_identifier(identifier: str) -> str:
    """安全引用已受控的表名，供 SQLite PRAGMA 使用。"""
    return '"' + identifier.replace('"', '""') + '"'


def _open_readonly_connection(database_path: Any) -> sqlite3.Connection:
    """使用 SQLite URI 只读模式打开演示数据库。"""
    uri = f"{database_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _ordered_allowed_tables(config: DataPilotConfig) -> list[str]:
    """按固定顺序返回允许表名，保证 Schema 输出可测试。"""
    effective = config.effective_allowed_tables()
    preferred = [name for name in PUBLIC_TABLE_NAMES if name in effective]
    extra = sorted(effective.difference(preferred))
    return [*preferred, *extra]


def load_allowed_schema(config: DataPilotConfig) -> dict[str, Any]:
    """读取允许访问表的真实 SQLite 元数据。

    该函数只读取 ``sqlite_master`` 与 PRAGMA 元数据，不执行调用者提供的 SQL。
    返回的表集合始终由 ``config.effective_allowed_tables()`` 决定，
    不会因为调用参数而扩大。
    """
    database_path = config.database_path
    if not database_path.is_file():
        return _failure("DATABASE_UNAVAILABLE", "演示数据库不存在或当前不可用。")

    connection: sqlite3.Connection | None = None
    try:
        connection = _open_readonly_connection(database_path)
        actual_rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        actual_tables = {
            str(row[0]).lower(): str(row[0])
            for row in actual_rows
            if row[0] is not None and not str(row[0]).lower().startswith("sqlite_")
        }

        tables: list[dict[str, Any]] = []
        relationships: list[dict[str, str]] = []
        effective_allowed = config.effective_allowed_tables()

        for requested_name in _ordered_allowed_tables(config):
            if requested_name not in effective_allowed:
                continue
            actual_name = actual_tables.get(requested_name)
            if actual_name is None:
                continue

            quoted_table = _quote_identifier(actual_name)
            column_rows = connection.execute(
                f"PRAGMA table_info({quoted_table})"
            ).fetchall()
            foreign_key_rows = connection.execute(
                f"PRAGMA foreign_key_list({quoted_table})"
            ).fetchall()

            columns = [
                {
                    "name": str(row[1]),
                    "type": str(row[2] or ""),
                    "primary_key": bool(row[5]),
                    "not_null": bool(row[3]) or bool(row[5]),
                    "default": row[4],
                }
                for row in column_rows
            ]

            foreign_keys: list[dict[str, str | None]] = []
            for row in foreign_key_rows:
                target_table = str(row[2])
                target_lower = target_table.lower()
                # 外键目标也不得泄露隐藏表或未授权表。
                if (
                    target_lower not in effective_allowed
                    or target_lower in config.hidden_tables
                    or target_lower.startswith("sqlite_")
                ):
                    continue

                foreign_key = {
                    "from_column": str(row[3]),
                    "to_table": target_table,
                    "to_column": str(row[4]) if row[4] is not None else None,
                }
                foreign_keys.append(foreign_key)
                relationships.append(
                    {
                        "from_table": actual_name,
                        "from_column": str(row[3]),
                        "to_table": target_table,
                        "to_column": str(row[4]) if row[4] is not None else "",
                    }
                )

            tables.append(
                {
                    "name": actual_name,
                    "columns": columns,
                    "foreign_keys": foreign_keys,
                }
            )

        return {
            "success": True,
            "error_type": None,
            "message": None,
            "tables": tables,
            "relationships": relationships,
            "text": "",
        }
    except sqlite3.Error:
        return _failure("DATABASE_UNAVAILABLE", "无法读取演示数据库的元数据。")
    finally:
        if connection is not None:
            connection.close()


def _format_schema_text(
    tables: list[dict[str, Any]],
    relationships: list[dict[str, str]],
) -> str:
    """生成适合 LLM 阅读的精简 Schema 文本。"""
    lines: list[str] = ["可访问的数据表及其字段："]
    for table in tables:
        lines.append(f"\n表 {table['name']}:")
        for column in table["columns"]:
            flags: list[str] = []
            if column["primary_key"]:
                flags.append("PK")
            if column["not_null"] and not column["primary_key"]:
                flags.append("NOT NULL")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            lines.append(f"  - {column['name']} {column['type']}{suffix}")

        if table["foreign_keys"]:
            lines.append("  外键关系:")
            for foreign_key in table["foreign_keys"]:
                target_column = foreign_key["to_column"] or "<主键>"
                lines.append(
                    f"  - {foreign_key['from_column']} -> "
                    f"{foreign_key['to_table']}.{target_column}"
                )

    if relationships:
        lines.append("\n表关联关系:")
        for relation in relationships:
            target_column = relation["to_column"] or "<主键>"
            lines.append(
                f"  - {relation['from_table']}.{relation['from_column']} -> "
                f"{relation['to_table']}.{target_column}"
            )

    return "\n".join(lines)


def get_database_schema(
    output_format: str = "json",
    config: DataPilotConfig | None = None,
) -> dict[str, Any]:
    """获取允许访问的数据表、字段、主键和外键关系。

    公共工具不暴露数据库路径或表白名单参数。``output_format`` 仅控制
    返回文本的侧重：``json`` 与 ``text`` 都会包含结构化 Schema，
    同时附带适合 LLM 阅读的 ``text`` 字段。
    """
    active_config = config or get_config()
    started_at = time.perf_counter()

    if output_format not in {"json", "text"}:
        result = _failure("INVALID_ARGUMENT", "output_format 仅支持 json 或 text。")
        append_audit_record(
            active_config,
            tool="get_database_schema",
            status="rejected",
            duration_ms=(time.perf_counter() - started_at) * 1000,
            error_type=result["error_type"],
            error_message=result["message"],
        )
        return result

    snapshot = load_allowed_schema(active_config)
    duration_ms = (time.perf_counter() - started_at) * 1000
    if not snapshot["success"]:
        append_audit_record(
            active_config,
            tool="get_database_schema",
            status="error",
            duration_ms=duration_ms,
            error_type=snapshot["error_type"],
            error_message=snapshot["message"],
        )
        return snapshot

    snapshot["text"] = _format_schema_text(
        snapshot["tables"], snapshot["relationships"]
    )
    snapshot["output_format"] = output_format

    append_audit_record(
        active_config,
        tool="get_database_schema",
        status="success",
        duration_ms=duration_ms,
        row_count=len(snapshot["tables"]),
    )
    return snapshot


def _get_database_schema_for_tool(output_format: str = "json") -> str:
    """LangChain Tool 的适配函数，只暴露安全的输出格式参数。"""
    result = get_database_schema(output_format=output_format)
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


get_database_schema_tool = StructuredTool.from_function(
    func=_get_database_schema_for_tool,
    name="get_database_schema",
    description=(
        "获取 DataPilot 演示销售数据库的安全 Schema，包括可访问表、字段类型、"
        "主键和外键关系。生成 SQL 前应先调用本工具；它不会暴露内部系统表。"
    ),
)


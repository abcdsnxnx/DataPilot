"""DeerFlow 2.3.0-dev Extension 适配层。

本模块只负责把 DataPilot 的三个核心函数注册为 ``ModelTool``。
真正的 SQL 校验和只读执行逻辑位于 ``datapilot.tools``，适配层不重复实现安全逻辑。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


try:
    from deerflow_extension_api import (
        ModelTool,
        PluginContribution,
        ToolContext,
        extension,
    )
except ModuleNotFoundError:
    # 当前仓库以源码子目录形式包含 extension-api；在未安装到当前环境时，
    # 仅为本仓库本地演示补充受控导入路径，不修改 DeerFlow 核心源码。
    _bundled_api = (
        Path(__file__).resolve().parent.parent
        / "deerflow-src"
        / "backend"
        / "packages"
        / "extension-api"
    )
    if _bundled_api.is_dir() and str(_bundled_api) not in sys.path:
        sys.path.insert(0, str(_bundled_api))
    from deerflow_extension_api import (
        ModelTool,
        PluginContribution,
        ToolContext,
        extension,
    )

from datapilot.tools.query_tool import execute_readonly_sql
from datapilot.tools.schema_tool import get_database_schema
from datapilot.tools.sql_retry import (
    MAX_ALLOWED_REPAIRS,
    RuntimeSQLRepairGuard,
)
from datapilot.tools.sql_validator import validate_sql


_RUNTIME_REPAIR_GUARD = RuntimeSQLRepairGuard(
    max_repairs=MAX_ALLOWED_REPAIRS,
)


_SQL_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sql": {
            "type": "string",
            "description": "待校验或执行的单条 SQLite SELECT SQL。",
        }
    },
    "required": ["sql"],
    "additionalProperties": False,
}

_SCHEMA_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "output_format": {
            "type": "string",
            "enum": ["json", "text"],
            "description": "期望的 Schema 展示侧重，默认 json。",
            "default": "json",
        }
    },
    "additionalProperties": False,
}


def _runtime_run_id(context: Any) -> str | None:
    """读取宿主注入的 run_id，不接受模型通过工具参数伪造身份。"""
    value = getattr(context, "run_id", None)
    return value if isinstance(value, str) and value.strip() else None


async def _schema_handler(
    arguments: Mapping[str, Any],
    _context: ToolContext,
) -> dict[str, Any]:
    """异步适配 get_database_schema。"""
    output_format = arguments.get("output_format", "json")
    if not isinstance(output_format, str):
        output_format = ""
    return await asyncio.to_thread(
        get_database_schema,
        output_format=output_format,
    )


async def _validate_handler(
    arguments: Mapping[str, Any],
    _context: ToolContext,
) -> dict[str, Any]:
    """异步适配 validate_sql。"""
    sql = arguments.get("sql", "")
    if not isinstance(sql, str):
        sql = ""
    run_id = _runtime_run_id(_context)
    blocked_result = _RUNTIME_REPAIR_GUARD.precheck(run_id)
    if blocked_result is not None:
        return blocked_result
    result = await asyncio.to_thread(validate_sql, sql)
    return _RUNTIME_REPAIR_GUARD.observe(run_id, result)


async def _execute_handler(
    arguments: Mapping[str, Any],
    _context: ToolContext,
) -> dict[str, Any]:
    """异步适配 execute_readonly_sql。"""
    sql = arguments.get("sql", "")
    if not isinstance(sql, str):
        sql = ""
    run_id = _runtime_run_id(_context)
    blocked_result = _RUNTIME_REPAIR_GUARD.precheck(run_id)
    if blocked_result is not None:
        return blocked_result
    result = await asyncio.to_thread(execute_readonly_sql, sql)
    return _RUNTIME_REPAIR_GUARD.observe(run_id, result)


def _build_contribution() -> PluginContribution:
    """构造包含三个 ModelTool 的插件贡献。"""
    return PluginContribution(
        namespace="datapilot",
        title="DataPilot 安全数据库分析",
        description="提供受控 Schema 获取、SQL AST 安全校验与 SQLite 只读查询。",
        enabled=True,
        tools=(
            ModelTool(
                name="get_database_schema",
                description=(
                    "获取允许访问的销售数据库 Schema（表、字段、主键、外键）。"
                    "编写任何 SQL 前必须先调用；内部系统表默认隐藏。"
                ),
                input_schema=_SCHEMA_INPUT_SCHEMA,
                handler=_schema_handler,
                group="datapilot",
            ),
            ModelTool(
                name="validate_sql",
                description=(
                    "使用 SQLGlot AST 校验单条 SQLite SQL 是否只读、安全且字段有效。"
                    "生成 SQL 后、执行前调用，并在得到 success=true 后才继续；拒绝多语句、"
                    "写操作、DDL、PRAGMA、ATTACH、内部表、未知字段与危险函数。"
                    "仅语法或字段类错误可依据结构化错误重新生成 SQL，最多修正 2 次；"
                    "安全拒绝必须立即停止，不得改写绕过。Extension 还会按宿主 run_id "
                    "强制执行跨调用次数上限。"
                ),
                input_schema=_SQL_INPUT_SCHEMA,
                handler=_validate_handler,
                group="datapilot",
            ),
            ModelTool(
                name="execute_readonly_sql",
                description=(
                    "校验并安全执行单条 SQLite SELECT 查询。使用只读连接、query_only、"
                    "authorizer、超时、行数及结果大小限制；内部会再次校验。最终回答只能"
                    "依据本工具 success=true 返回的真实 rows，不得编造数据。"
                    "同一 run 的 SQL 自动修正最多 2 次，安全拒绝后禁止继续尝试。"
                ),
                input_schema=_SQL_INPUT_SCHEMA,
                handler=_execute_handler,
                group="datapilot",
            ),
        ),
    )


@extension(api="0.2.16", name="datapilot")
def install(registry: Any, config: Mapping[str, Any]) -> None:
    """DeerFlow Extension 安装入口。

    ``config`` 留给宿主扩展配置；当前阶段的数据库路径和资源限制固定在
    ``datapilot.tools.config``，不从模型工具参数读取。
    """
    _ = config
    accepted = registry.plugin(_build_contribution())
    if accepted is False:
        raise RuntimeError("当前 DeerFlow 宿主不支持 PluginContribution 工具注册。")


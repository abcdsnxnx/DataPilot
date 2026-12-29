"""DataPilot 工具审计日志。

演示业务库以 SQLite 只读模式打开，因此审计记录不写入业务库，
而是写入独立的 JSONL 文件。该文件不参与业务查询，也不会改变数据库内容。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from datapilot.tools.config import DataPilotConfig


logger = logging.getLogger(__name__)


def append_audit_record(
    config: DataPilotConfig,
    *,
    tool: str,
    status: str,
    duration_ms: float,
    sql: str | None = None,
    row_count: int = 0,
    error_type: str | None = None,
    error_message: str | None = None,
    extra: dict[str, Any] | None = None,
) -> bool:
    """追加一条结构化审计记录。

    返回值表示审计文件是否成功写入。日志写入失败不会把内部绝对路径
    暴露给 Agent，只会在服务端日志中记录一次警告。
    """
    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tool": tool,
        "status": status,
        "duration_ms": round(max(duration_ms, 0.0), 3),
        "row_count": row_count,
        "error_type": error_type,
        "error_message": error_message,
    }

    if sql is not None:
        # 超长输入只保留受控长度，避免审计日志被异常请求无限放大。
        record["sql"] = sql[: config.max_sql_length]
        record["sql_length"] = len(sql)

    if extra:
        record.update(extra)

    try:
        config.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with config.audit_log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, allow_nan=False))
            file.write("\n")
        return True
    except (OSError, TypeError, ValueError):
        logger.warning("DataPilot 审计日志写入失败")
        return False


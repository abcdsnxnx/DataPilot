"""DataPilot 数据库工具的统一配置。

数据库路径、允许访问的表和资源限制都由受控配置决定。
面向 Agent 的公共工具接口不会暴露 ``db_path`` 或 ``allowed_tables`` 参数，
避免调用者自行扩大访问范围。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final


DATAPILOT_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_PATH: Final[Path] = DATAPILOT_ROOT / "data" / "sales_demo.db"
DEFAULT_AUDIT_LOG_PATH: Final[Path] = DATAPILOT_ROOT / "data" / "query_audit.jsonl"

# 第二阶段默认只向分析 Agent 暴露 7 张业务表。
# sys_user 与 task_execution_log 属于内部表，默认隐藏且禁止 SQL 访问。
PUBLIC_TABLE_NAMES: Final[tuple[str, ...]] = (
    "dim_date",
    "dim_product_category",
    "dim_product",
    "dim_region",
    "dim_customer",
    "fact_sales_order",
    "fact_sales_item",
)

HIDDEN_TABLE_NAMES: Final[frozenset[str]] = frozenset(
    {
        "sys_user",
        "task_execution_log",
    }
)

# 文件、扩展加载或动态执行相关函数；在 AST 和 SQLite authorizer 两层都拒绝。
DANGEROUS_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {
        "load_extension",
        "readfile",
        "writefile",
        "edit",
        "fts3_tokenizer",
        "eval",
        "system",
        "shell",
        "exec",
    }
)


@dataclass(frozen=True)
class DataPilotConfig:
    """数据库工具的不可变配置。

    测试可以使用临时审计日志路径或更短的超时时间；公共工具始终使用
    ``get_config()`` 返回的默认配置，不接受外部路径参数。
    """

    database_path: Path = DEFAULT_DATABASE_PATH
    allowed_tables: frozenset[str] = field(
        default_factory=lambda: frozenset(PUBLIC_TABLE_NAMES)
    )
    hidden_tables: frozenset[str] = field(default_factory=lambda: HIDDEN_TABLE_NAMES)
    audit_log_path: Path = DEFAULT_AUDIT_LOG_PATH
    max_sql_length: int = 10_000
    max_rows: int = 100
    query_timeout_seconds: float = 5.0
    max_cell_chars: int = 2_048
    max_result_bytes: int = 60 * 1024
    max_sqlite_value_bytes: int = 1024 * 1024
    progress_handler_interval: int = 1_000

    def __post_init__(self) -> None:
        """规范化路径与表名，并拒绝明显不合理的资源限制。"""
        object.__setattr__(self, "database_path", Path(self.database_path))
        object.__setattr__(self, "audit_log_path", Path(self.audit_log_path))
        object.__setattr__(
            self,
            "allowed_tables",
            frozenset(name.lower() for name in self.allowed_tables),
        )
        object.__setattr__(
            self,
            "hidden_tables",
            frozenset(name.lower() for name in self.hidden_tables),
        )

        if self.max_sql_length <= 0:
            raise ValueError("max_sql_length 必须大于 0")
        if self.max_rows <= 0:
            raise ValueError("max_rows 必须大于 0")
        if self.query_timeout_seconds <= 0:
            raise ValueError("query_timeout_seconds 必须大于 0")
        if self.max_cell_chars <= 0:
            raise ValueError("max_cell_chars 必须大于 0")
        if self.max_result_bytes <= 0:
            raise ValueError("max_result_bytes 必须大于 0")
        if self.max_sqlite_value_bytes <= 0:
            raise ValueError("max_sqlite_value_bytes 必须大于 0")
        if self.progress_handler_interval <= 0:
            raise ValueError("progress_handler_interval 必须大于 0")

    def effective_allowed_tables(self) -> frozenset[str]:
        """返回实际允许访问的表，始终排除隐藏表和 SQLite 内部表。"""
        return frozenset(
            name
            for name in self.allowed_tables
            if name not in self.hidden_tables
            and name not in HIDDEN_TABLE_NAMES
            and not name.startswith("sqlite_")
        )


DEFAULT_CONFIG: Final[DataPilotConfig] = DataPilotConfig()


def get_config() -> DataPilotConfig:
    """返回公共工具使用的受控默认配置。"""
    return DEFAULT_CONFIG


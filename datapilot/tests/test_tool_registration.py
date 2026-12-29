# ================================================================
# DataPilot Phase 2 DeerFlow Registration Compatibility Tests
# Description: 验证 tools 配置解析路径和 Extension 插件贡献契约。
# ================================================================

from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = PROJECT_ROOT / "deerflow-src" / "backend" / "packages" / "harness"
EXTENSION_API_PATH = (
    PROJECT_ROOT / "deerflow-src" / "backend" / "packages" / "extension-api"
)
for source_path in (HARNESS_PATH, EXTENSION_API_PATH):
    if source_path.is_dir() and str(source_path) not in sys.path:
        sys.path.insert(0, str(source_path))

from langchain.tools import BaseTool

from datapilot.extension import install
from deerflow_extension_api import PluginContribution
from deerflow_extension_api.testing import TestRegistry


class RecordingRegistry(TestRegistry):
    """记录 plugin() 注册结果的轻量测试注册表。"""

    def __init__(self) -> None:
        super().__init__()
        self.plugins: list[PluginContribution] = []

    def plugin(self, contribution: PluginContribution) -> bool:
        self.plugins.append(contribution)
        return True


class TestDeerFlowToolRegistration(unittest.TestCase):
    """验证当前 DeerFlow 的两种工具发现路径。"""

    def test_01_tools_config_provider_paths_resolve_to_base_tool(self) -> None:
        """config.tools 的 module:variable 路径必须解析为 LangChain BaseTool。"""
        from deerflow.reflection import resolve_variable

        providers = {
            "datapilot.tools.schema_tool:get_database_schema_tool": "get_database_schema",
            "datapilot.tools.sql_validator:validate_sql_tool": "validate_sql",
            "datapilot.tools.query_tool:execute_readonly_sql_tool": "execute_readonly_sql",
        }
        for use_path, expected_name in providers.items():
            with self.subTest(use_path=use_path):
                tool = resolve_variable(use_path, BaseTool)
                self.assertIsInstance(tool, BaseTool)
                self.assertEqual(tool.name, expected_name)

    def test_02_extension_install_registers_three_model_tools(self) -> None:
        """Extension 安装入口应注册三个异步 ModelTool，且不暴露越权参数。"""
        self.assertEqual(getattr(install, "__deerflow_api__", None), "0.2.16")
        self.assertEqual(getattr(install, "__deerflow_name__", None), "datapilot")

        registry = RecordingRegistry()
        install(registry, {})

        self.assertEqual(len(registry.plugins), 1)
        contribution = registry.plugins[0]
        self.assertEqual(contribution.namespace, "datapilot")
        self.assertTrue(contribution.enabled)
        self.assertEqual(
            {tool.name for tool in contribution.tools},
            {"get_database_schema", "validate_sql", "execute_readonly_sql"},
        )

        for tool in contribution.tools:
            with self.subTest(tool=tool.name):
                self.assertTrue(inspect.iscoroutinefunction(tool.handler))
                properties = tool.input_schema.get("properties", {})
                self.assertNotIn("db_path", properties)
                self.assertNotIn("allowed_tables", properties)
                self.assertEqual(tool.input_schema.get("type"), "object")

    def test_03_extension_handlers_call_core_tools(self) -> None:
        """异步 Extension handler 应能返回核心工具的结构化结果。"""
        registry = RecordingRegistry()
        install(registry, {})
        tools = {tool.name: tool for tool in registry.plugins[0].tools}

        # 当前 Windows 执行环境创建 asyncio 事件循环时可能在 socketpair
        # 初始化阶段阻塞。这里用“立即完成的 awaitable”替换 to_thread，
        # 直接驱动协程，验证 handler 的参数解析和核心工具调用链；
        # 生产代码仍保留 asyncio.to_thread，避免在真实服务中阻塞事件循环。
        async def immediate_to_thread(func, /, *args, **kwargs):
            return func(*args, **kwargs)

        def run_without_event_loop(coroutine):
            try:
                coroutine.send(None)
            except StopIteration as exc:
                return exc.value
            coroutine.close()
            raise AssertionError("Extension handler 不应产生未完成的异步等待。")

        with patch(
            "datapilot.extension.asyncio.to_thread",
            side_effect=immediate_to_thread,
        ):
            schema_result = run_without_event_loop(
                tools["get_database_schema"].handler(
                    {"output_format": "json"},
                    None,  # handler 不读取上下文，测试中传入空占位即可
                )
            )
        self.assertTrue(schema_result["success"])
        self.assertEqual(len(schema_result["tables"]), 7)

        with patch(
            "datapilot.extension.asyncio.to_thread",
            side_effect=immediate_to_thread,
        ):
            query_result = run_without_event_loop(
                tools["execute_readonly_sql"].handler(
                    {"sql": "SELECT product_id FROM dim_product LIMIT 2"},
                    None,
                )
            )
        self.assertTrue(query_result["success"])
        self.assertEqual(query_result["row_count"], 2)


if __name__ == "__main__":
    unittest.main()


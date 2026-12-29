"""DataPilot Phase 3B 运行时工具权限测试。

本模块只做离线装配，不调用真实大模型。测试通过 DeerFlow 当前真实的
``assemble_lead_agent`` 路径检查 ``datapilot-sales`` 最终可见的工具集合，
避免仅根据配置层 ``tool_groups`` 推断运行时权限。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = PROJECT_ROOT / "deerflow-src" / "backend"
HARNESS_PATH = BACKEND_ROOT / "packages" / "harness"
EXTENSION_API_PATH = BACKEND_ROOT / "packages" / "extension-api"
for source_path in (HARNESS_PATH, EXTENSION_API_PATH):
    if source_path.is_dir() and str(source_path) not in sys.path:
        sys.path.insert(0, str(source_path))

from datapilot.extension import install
from deerflow.agents.lead_agent import agent as lead_agent_module
from deerflow.config.agents_config import AgentConfig, AgentDefinition
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.extensions import ExtensionRegistry, bind_agent_build_extensions
from deerflow.extensions.plugin_tools import plugin_tool_name
from deerflow.agents.middlewares.tool_declarations import collect_declared_tools


AGENT_CONFIG_PATH = (
    PROJECT_ROOT
    / "deerflow-src"
    / ".deer-flow"
    / "users"
    / "default"
    / "agents"
    / "datapilot-sales"
    / "config.yaml"
)
AGENT_SOUL_PATH = AGENT_CONFIG_PATH.with_name("SOUL.md")

DATAPILOT_TOOL_NAMES = frozenset(
    {
        plugin_tool_name("datapilot", "get_database_schema"),
        plugin_tool_name("datapilot", "validate_sql"),
        plugin_tool_name("datapilot", "execute_readonly_sql"),
    }
)


def _build_app_config() -> AppConfig:
    """构造测试专用 AppConfig，避免读取本机可能包含密钥的 config.yaml。"""
    return AppConfig(
        models=[
            ModelConfig(
                name="offline-test-model",
                display_name="offline-test-model",
                description=None,
                use="langchain_openai:ChatOpenAI",
                model="offline-test-model",
                supports_thinking=False,
                supports_vision=False,
            )
        ],
        sandbox=SandboxConfig(use="deerflow.sandbox.local:LocalSandboxProvider"),
    )


def _build_loaded_extensions() -> Any:
    """使用真实 Extension 安装入口构造内存扩展快照。"""
    registry = ExtensionRegistry()
    with registry.attributed_to("datapilot.tests"):
        install(registry, {})
        # 注册一个只读 observer，让 DeerFlow 走真实的 assembly descriptor
        # 构建路径；测试因此可以核对 descriptor 中的 Agent 名称，而不必
        # 假设没有 observer 时也会生成 descriptor。
        registry.agent_assembly_observer(_NoopAssemblyObserver())
    return registry.build()


class _NoopAssemblyObserver:
    """满足 Assembly observer 协议的空实现，不记录或修改装配结果。"""

    def on_agent_assembled(self, _app_store: Any, _descriptor: Any) -> None:
        return None


def _load_datapilot_definition() -> AgentDefinition:
    """读取磁盘上的真实 DataPilot Agent 配置与 SOUL。"""
    raw_config = yaml.safe_load(AGENT_CONFIG_PATH.read_text(encoding="utf-8"))
    return AgentDefinition(
        config=AgentConfig.model_validate(raw_config),
        soul=AGENT_SOUL_PATH.read_text(encoding="utf-8"),
    )


def _assemble_offline(agent_name: str | None) -> tuple[list[str], Any]:
    """离线装配指定 Agent，返回最终传给 create_agent 的工具名与装配结果。"""
    app_config = _build_app_config()
    loaded_extensions = _build_loaded_extensions()
    definition = (
        _load_datapilot_definition() if agent_name == "datapilot-sales" else None
    )

    def fake_create_chat_model(**_kwargs: Any) -> object:
        # 返回轻量占位对象即可；工具权限由真实装配流程决定，不调用模型。
        return object()

    def fake_create_agent(**kwargs: Any) -> dict[str, Any]:
        return kwargs

    config: dict[str, Any] = {"configurable": {"thread_id": "phase3b-offline"}}
    if agent_name is not None:
        config["configurable"]["agent_name"] = agent_name

    with (
        bind_agent_build_extensions(loaded_extensions),
        patch.object(
            lead_agent_module,
            "load_agent_definition",
            return_value=definition,
        ),
        patch.object(
            lead_agent_module,
            "create_chat_model",
            side_effect=fake_create_chat_model,
        ),
        patch.object(
            lead_agent_module,
            "create_agent",
            side_effect=fake_create_agent,
        ),
    ):
        assembly = lead_agent_module.assemble_lead_agent(
            config,
            app_config=app_config,
        )

    tools = list(assembly.graph["tools"])
    return [str(tool.name) for tool in tools], assembly


class TestDataPilotAgentToolPermissions(unittest.TestCase):
    """验证配置层权限与运行时最终权限一致。"""

    def test_01_datapilot_extension_exposes_expected_runtime_names(self) -> None:
        """三个插件工具经过宿主命名后仍能被运行时识别。"""
        tool_names, _ = _assemble_offline("datapilot-sales")

        self.assertTrue(
            DATAPILOT_TOOL_NAMES.issubset(set(tool_names)),
            f"缺少 DataPilot 工具；实际工具={tool_names}",
        )

    def test_02_datapilot_sales_uses_fail_closed_runtime_whitelist(self) -> None:
        """专用 Agent 只能看到 DataPilot 工具和显式保留的澄清工具。"""
        tool_names, _ = _assemble_offline("datapilot-sales")
        expected = {
            *DATAPILOT_TOOL_NAMES,
            "ask_clarification",
        }

        self.assertEqual(
            set(tool_names),
            expected,
            "datapilot-sales 出现了未授权运行时工具；"
            f"实际工具={sorted(tool_names)}",
        )

    def test_03_management_and_execution_tools_are_not_injected(self) -> None:
        """管理、Shell、Python、文件和调度类工具不得进入专用 Agent。"""
        tool_names, _ = _assemble_offline("datapilot-sales")

        forbidden = {
            "setup_agent",
            "update_agent",
            "bash",
            "python",
            "read_file",
            "write_file",
            "task",
            "list_uploaded_files",
            "present_files",
            "present_shared_artifact",
            "review_skill_package",
            "inspect_run_status",
        }
        leaked = sorted(forbidden.intersection(tool_names))
        self.assertEqual(leaked, [], f"专用 Agent 暴露了越权工具：{leaked}")

    def test_04_default_lead_agent_is_not_a_datapilot_controlled_entry(self) -> None:
        """默认 lead_agent 不套用 DataPilot 专用白名单，保留框架原能力。"""
        tool_names, assembly = _assemble_offline(None)

        self.assertNotEqual(set(tool_names), set(DATAPILOT_TOOL_NAMES))
        self.assertEqual(assembly.descriptor.agent_name, "lead-agent")
        # 离线 AppConfig 不会加载本地文件系统工具，因此这里断言默认
        # Agent 确实保留了其宿主工具（而不是 DataPilot 的严格白名单）。
        # 这比仅检查某一个可选的 Shell 工具更能证明白名单没有误伤默认入口。
        self.assertTrue(
            {
                "inspect_run_status",
                "present_files",
                "review_skill_package",
            }.issubset(set(tool_names)),
            f"默认 Agent 的原有通用工具被意外移除；实际工具={sorted(tool_names)}",
        )

    def test_05_middleware_declared_tools_also_respect_whitelist(self) -> None:
        """create_agent 合并的中间件声明工具同样不能越过 DataPilot 白名单。"""
        tool_names, assembly = _assemble_offline("datapilot-sales")
        declared_names = {
            tool.name
            for tool in collect_declared_tools(assembly.graph["middleware"])
        }
        self.assertTrue(
            declared_names.issubset(set(tool_names)),
            f"中间件声明了未授权工具；声明={sorted(declared_names)}，白名单={sorted(tool_names)}",
        )

    def test_06_forged_datapilot_name_without_provenance_is_removed(self) -> None:
        """仅伪造 DataPilot 工具名、没有宿主 provenance 的工具必须被移除。"""
        from types import SimpleNamespace

        forged = SimpleNamespace(
            name=plugin_tool_name("datapilot", "execute_readonly_sql"),
            metadata={},
        )
        kept = lead_agent_module._restrict_datapilot_sales_tools([forged])
        self.assertEqual(kept, [])


if __name__ == "__main__":
    unittest.main()

"""backend/orchestration/ports.py — 端口层（13 号设计 §3.2，14 号 §3.0 前置横切）。

端口-适配器五层架构的依赖倒置核心：应用层/领域层只 import 本文件；
基础设施层实现端口；接口层（main.py）组装。

规则：
- 本文件只依赖标准库 typing，零 backend import（避免循环依赖）；
- Protocol 方法体统一 ``...``（纯接口声明，无实现）；
- 全部 ``@runtime_checkable``，便于测试/运行时 isinstance 校验；
- 实现类按结构类型兼容即可（Python 鸭子类型），无需显式继承。

状态：2026-08-10 随 14 号前置横切落地。13 号文档 §3.1 称「共 12 个」，
实际 §3.2 表格列出 11 个（行 186-225），以表格为准（文档措辞后续统一）。
"""

from typing import Any, AsyncIterator, Protocol, runtime_checkable


@runtime_checkable
class RoleTurnRunner(Protocol):
    """单角色一轮 LLM 工具循环（role_runner.run_role_turn 实现）。

    签名对齐实际实现（13 号 §3.2 草案为 (state, ctx, role, *args)；
    实际为 (state, ctx, rc, llm_messages, tools, *, ...)，rc=RoleContext 内含 role）。
    """

    async def run_role_turn(
        self,
        state: Any,
        ctx: Any,
        rc: Any,
        llm_messages: list,
        tools: list,
        **kwargs: Any,
    ) -> dict:
        ...


@runtime_checkable
class ToolSchemaProvider(Protocol):
    """工具注册表只读视图（tool_registry 实现）。"""

    def list_openai_schemas(self, only_readonly: bool = False) -> list:
        ...

    def get(self, name: str) -> Any:
        ...


@runtime_checkable
class CheckpointPort(Protocol):
    """崩溃恢复检查点（checkpoint.CheckpointManager 实现，备忘录模式）。"""

    async def maybe_recover(self, state: Any, ctx: Any) -> bool:
        ...

    async def finish(self, status: str) -> None:
        ...


@runtime_checkable
class BudgetService(Protocol):
    """预算检查与建议（orchestration/budget.py 实现）。"""

    def check(self, state: Any) -> str:
        """返回 none/notice/warn/exceed 之一。"""

    def advise(self, state: Any, ws: Any) -> None:
        ...


@runtime_checkable
class StateStore(Protocol):
    """PipelineState 持久化（orchestration/store.py PipelineStore 实现）。"""

    def load(self, conv_id: str) -> Any:
        ...

    def save(self, state: Any) -> None:
        ...


@runtime_checkable
class LLMClient(Protocol):
    """LLM 调用（llm/client.py LLMManager 实现，ISP 拆分后窄接口）。"""

    async def chat_completion(self, messages: list, **kwargs: Any) -> str:
        ...

    async def stream_chat_with_tools(self, messages: list, **kwargs: Any) -> AsyncIterator[tuple]:
        ...


@runtime_checkable
class TextIntentClassifier(Protocol):
    """文本意图判定（14 号阶段 3 的 TextIntentClassifier 实现）。"""

    def classify(self, text: str, ctx: Any) -> Any:
        ...


@runtime_checkable
class MessageStore(Protocol):
    """消息持久化（memory message repo 实现）。"""

    def add_message(self, conv_id: str, role: str, content: str, **kwargs: Any) -> None:
        ...

    def get_messages(self, conv_id: str, **kwargs: Any) -> list:
        ...


@runtime_checkable
class EventPublisher(Protocol):
    """事件发布（EventBus 实现，观察者模式）。"""

    async def publish(self, type: str, **payload: Any) -> None:
        ...


@runtime_checkable
class DelegationPort(Protocol):
    """程序化委派（14 号阶段 5 DelegationService 实现）。"""

    async def delegate(self, state: Any, ctx: Any, goal: str, role: str, **kwargs: Any) -> dict:
        ...


@runtime_checkable
class ConfigProviderPort(Protocol):
    """配置读写（config 适配器实现，消除对 llm.providers 的反向依赖）。"""

    def load(self) -> dict:
        ...

    def save(self, cfg: dict) -> None:
        ...

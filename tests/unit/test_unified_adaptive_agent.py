"""统一自适应受控 Agent 架构（Plan-First Adaptive Agent）核心不变量测试。

覆盖：
1. 快路径零额外补查 LLM（常规请求直接走 Seed → SufficiencyGate → Decision）；
2. 零结果 / 缺失分组 / 对比不全 / 证据不足自动唤醒受控 adaptive_refine 补查；
3. 精确单品 dossier、闲聊、需澄清与 lite 模式跳过补查；
4. 预算硬顶防死循环（最多 MAX_ADAPTIVE_REFINE_ROUNDS 轮）且严禁写工具；
5. visual 幂等保护、prepare 不重复调 QU、max reasoning 复用 Router sub_queries。
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.framework.tools.protocols import ToolResult
from app.schemas.workflow import RetrievalPlan, SubQuery, WorkflowState
from app.workflow.adaptive_agent import (
    MAX_ADAPTIVE_REFINE_ROUNDS,
    build_adaptive_workflow,
    evaluate_sufficiency_gaps,
    run_adaptive_workflow,
)


def _fake_registry(invoke=None):
    spec_read = SimpleNamespace(
        name="shopping.search",
        permission="read",
        category="shopping",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    )
    tool_read = SimpleNamespace(spec=spec_read)
    return SimpleNamespace(
        get_optional=lambda name: tool_read if name == "shopping.search" else None,
        openai_schemas=lambda llm_only=True: [
            {
                "type": "function",
                "function": {
                    "name": "shopping.search",
                    "description": "search products",
                    "parameters": spec_read.parameters,
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cart.add",
                    "description": "write tool must be filtered out in adaptive refine",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ],
        invoke=invoke or AsyncMock(return_value=ToolResult(message="ok")),
    )


def test_sufficiency_gate_fast_path_for_normal_results():
    state = WorkflowState(
        user_query="推荐500元以内蓝牙耳机",
        intent="recommend",
        retrieved_products=[{"product_id": "P1", "title": "耳机A", "price": 299}],
        sufficiency_report={"sufficient": True},
    )
    assert evaluate_sufficiency_gaps(state) == []


def test_sufficiency_gate_detects_empty_and_missing_group_and_compare():
    empty_state = WorkflowState(user_query="找一款小众防晒", intent="recommend", retrieved_products=[])
    assert "empty_candidates" in evaluate_sufficiency_gaps(empty_state)

    missing_group_state = WorkflowState(
        user_query="买零食和饮品",
        intent="bundle",
        retrieved_products=[{"product_id": "P1", "title": "零食"}],
        retrieval_groups=[
            {"group_id": "g1", "role": "零食", "product_ids": ["P1"]},
            {"group_id": "g2", "role": "饮品", "product_ids": []},
        ],
    )
    assert "missing_group" in evaluate_sufficiency_gaps(missing_group_state)

    compare_state = WorkflowState(
        user_query="对比索尼和Bose耳机",
        intent="compare",
        retrieved_products=[
            {"product_id": "P1", "title": "索尼"},
            {"product_id": "P2", "title": "Bose"},
        ],
    )
    assert "compare_incomplete" in evaluate_sufficiency_gaps(compare_state)

    risk_state = WorkflowState(
        user_query="敏感肌用这款会过敏吗",
        intent="risk_check",
        retrieved_products=[{"product_id": "P1", "title": "面霜"}],
        sufficiency_report={"sufficient": False},
    )
    assert "insufficient_evidence" in evaluate_sufficiency_gaps(risk_state)


def test_sufficiency_gate_skips_lite_chitchat_clarify_and_exact_dossier():
    assert evaluate_sufficiency_gaps(WorkflowState(user_query="买耳机", mode="lite", intent="recommend")) == []
    assert evaluate_sufficiency_gaps(WorkflowState(user_query="你好", intent="chitchat")) == []
    assert evaluate_sufficiency_gaps(WorkflowState(user_query="买手机", intent="recommend", needs_clarification=True)) == []
    exact_state = WorkflowState(
        user_query="介绍这款耳机",
        intent="recommend",
        retrieval_scope="exact_product",
        resolved_product_ids=["P1"],
        focus_product_id="P1",
        product_dossiers={"P1": {"product_id": "P1"}},
        retrieved_products=[{"product_id": "P1"}],
    )
    assert evaluate_sufficiency_gaps(exact_state) == []


def test_adaptive_workflow_fast_path_skips_refine_llm():
    """80% 常规请求：确定性首步命中后直接收敛，不触发 adaptive_refine LLM。"""
    refine_llm_calls = {"n": 0}

    async def fake_router(state: WorkflowState) -> WorkflowState:
        state.intent = "recommend"
        return state

    async def fake_seed(state: WorkflowState) -> WorkflowState:
        state.retrieved_products = [{"product_id": "P1", "title": "降噪耳机", "price": 399}]
        state.evidence_list = [{"evidence_id": "E1", "product_id": "P1", "content": "续航30小时"}]
        state.structured_retrieval_report = {"version": "v9"}
        return state

    async def fake_decision(state: WorkflowState) -> WorkflowState:
        state.decision_results = [{"product_id": "P1", "recommendation_level": "strong_recommend"}]
        return state

    async def unexpected_chat_with_tools(*_a, **_kw):
        refine_llm_calls["n"] += 1
        return {"tool_calls": [], "content": ""}

    gw = SimpleNamespace(chat_with_tools=unexpected_chat_with_tools)
    with (
        patch("app.workflow.adaptive_agent._node_router", side_effect=fake_router),
        patch("app.workflow.adaptive_agent._node_seed_execute", side_effect=fake_seed),
        patch("app.workflow.adaptive_agent._node_decision", side_effect=fake_decision),
        patch("app.model_gateway.gateway.get_model_gateway", return_value=gw),
    ):
        graph = build_adaptive_workflow(include_response=False).compile()
        out = asyncio.run(graph.ainvoke(WorkflowState(user_query="推荐降噪耳机")))

    assert out["adaptive_refined"] is False
    assert out["adaptive_refine_rounds"] == 0
    assert refine_llm_calls["n"] == 0
    assert [p["product_id"] for p in out["retrieved_products"]] == ["P1"]


def test_adaptive_workflow_triggers_bounded_refine_on_empty_candidates_and_filters_write_tools():
    """首步零候选时自动进入补查，只暴露只读工具，补到候选后 1 轮即停。"""
    seen_schemas: list[list[str]] = []

    async def fake_router(state: WorkflowState) -> WorkflowState:
        state.intent = "recommend"
        return state

    async def fake_seed(state: WorkflowState) -> WorkflowState:
        state.retrieved_products = []
        return state

    async def fake_decision(state: WorkflowState) -> WorkflowState:
        state.decision_results = [{"product_id": p["product_id"]} for p in state.retrieved_products]
        return state

    async def fake_chat_with_tools(_cap, _msgs, schemas, system=""):
        seen_schemas.append([s["function"]["name"] for s in schemas])
        return {
            "tool_calls": [{"id": "ref_1", "name": "shopping.search", "args": {"query": "蓝牙耳机"}}],
            "content": "",
        }

    async def fake_invoke(name, _args, ctx):
        if name == "shopping.search":
            ctx.state.retrieved_products = [{"product_id": "P_FOUND", "title": "补搜耳机", "price": 299}]
            ctx.state.structured_retrieval_report = {"version": "v9"}
            return ToolResult(message="补搜命中 1 件")
        return ToolResult(ok=False, error="unexpected")

    gw = SimpleNamespace(chat_with_tools=fake_chat_with_tools)
    reg = _fake_registry(invoke=fake_invoke)
    with (
        patch("app.workflow.adaptive_agent._node_router", side_effect=fake_router),
        patch("app.workflow.adaptive_agent._node_seed_execute", side_effect=fake_seed),
        patch("app.workflow.adaptive_agent._node_decision", side_effect=fake_decision),
        patch("app.model_gateway.gateway.get_model_gateway", return_value=gw),
        patch("app.workflow.adaptive_agent.get_tool_registry", return_value=reg),
        patch("app.providers.tools.get_tool_registry", return_value=reg),
    ):
        graph = build_adaptive_workflow(include_response=False).compile()
        out = asyncio.run(graph.ainvoke(WorkflowState(user_query="找一款小众降噪耳机")))

    assert out["adaptive_refined"] is True
    assert out["adaptive_refine_rounds"] == 1
    assert out["adaptive_gaps"] == []
    assert [p["product_id"] for p in out["retrieved_products"]] == ["P_FOUND"]
    assert seen_schemas == [["shopping.search"]]  # cart.add 写工具被物理过滤


def test_adaptive_refine_respects_hard_round_cap():
    """即便模型每轮都发新查询且始终无命中，补查轮次也必须严格停在 MAX_ADAPTIVE_REFINE_ROUNDS。"""
    counter = itertools.count(1)

    async def fake_router(state: WorkflowState) -> WorkflowState:
        state.intent = "recommend"
        return state

    async def fake_seed(state: WorkflowState) -> WorkflowState:
        state.retrieved_products = []
        return state

    async def fake_decision(state: WorkflowState) -> WorkflowState:
        return state

    async def endless_chat(_cap, _msgs, _schemas, system=""):
        n = next(counter)
        return {
            "tool_calls": [{"id": f"r{n}", "name": "shopping.search", "args": {"query": f"不同词_{n}"}}],
            "content": "",
        }

    gw = SimpleNamespace(chat_with_tools=endless_chat)
    reg = _fake_registry(invoke=AsyncMock(return_value=ToolResult(message="0 results")))
    with (
        patch("app.workflow.adaptive_agent._node_router", side_effect=fake_router),
        patch("app.workflow.adaptive_agent._node_seed_execute", side_effect=fake_seed),
        patch("app.workflow.adaptive_agent._node_decision", side_effect=fake_decision),
        patch("app.model_gateway.gateway.get_model_gateway", return_value=gw),
        patch("app.workflow.adaptive_agent.get_tool_registry", return_value=reg),
        patch("app.providers.tools.get_tool_registry", return_value=reg),
    ):
        graph = build_adaptive_workflow(include_response=False).compile()
        out = asyncio.run(graph.ainvoke(WorkflowState(user_query="不存在的商品")))

    assert out["adaptive_refined"] is True
    assert out["adaptive_refine_rounds"] == MAX_ADAPTIVE_REFINE_ROUNDS


def test_visual_node_is_idempotent():
    """图入口已解析 visual_result 后，二次进入 _node_visual 不应重复调用视觉模型。"""
    from app.workflow.graph import _node_visual

    parse_mock = AsyncMock(return_value={"product_name": "new"})
    state = WorkflowState(
        user_query="看看这个",
        image_url="/api/uploads/demo.jpg",
        visual_result={"product_name": "已识别商品", "confidence": 0.9},
    )
    with patch("app.workflow.graph._visual.parse", parse_mock):
        out = asyncio.run(_node_visual(state))

    parse_mock.assert_not_awaited()
    assert out.visual_result["product_name"] == "已识别商品"


def test_prepare_and_max_reasoning_skip_duplicate_llm_when_router_populated():
    """前置 Router 已提供 intent 与 sub_queries 时，prepare 不重调 QU、max 不重调 _make_plan。"""
    from app.workflow.react.max.reasoning import invoke_llm
    from app.workflow.react.nodes.prepare import prepare

    state = WorkflowState(
        user_query="配一套通勤穿搭",
        mode="max",
        intent="bundle",
        retrieval_plan=RetrievalPlan(
            sub_queries=[
                SubQuery(role="上衣", query="通勤衬衫"),
                SubQuery(role="裤子", query="西装裤"),
            ]
        ),
    )

    qu_mock = AsyncMock()
    with patch("app.agents.router_agent.aunderstand_query", qu_mock):
        state = asyncio.run(prepare(state))
    qu_mock.assert_not_awaited()
    assert "子目标：上衣/裤子" in state.messages[0]["content"]

    state.round_no = 1
    plan_mock = AsyncMock(return_value=[])
    gw = SimpleNamespace(chat_with_tools=AsyncMock(return_value={"tool_calls": [], "content": "done"}))
    reg = _fake_registry()
    with (
        patch("app.workflow.react.max.reasoning._make_plan", plan_mock),
        patch("app.model_gateway.gateway.get_model_gateway", return_value=gw),
        patch("app.providers.tools.get_tool_registry", return_value=reg),
    ):
        state = asyncio.run(invoke_llm(state))

    plan_mock.assert_not_awaited()
    assert [t["desc"] for t in state.deliberation.todos] == ["检索上衣", "检索裤子"]


def test_run_adaptive_workflow_mock_smoke():
    """MOCK 模式下可直接跑通统一自适应工作流端到端。"""
    state = asyncio.run(
        run_adaptive_workflow(
            user_query="你好",
            session_id="s_mock_adapt",
            no_response=False,
            use_cache=False,
        )
    )
    assert state.answer

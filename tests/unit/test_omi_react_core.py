"""纯血受控 Omi ReAct Agent 核心与精准 ResponseGuard 回归测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.framework.tools.protocols import ToolResult
from app.schemas.workflow import WorkflowState
from app.services.session_turn_buffer import get_session_turn_buffer
from app.verification.response_delivery import finalize_response
from app.verification.response_guard import ResponseGuard
from app.workflow.omi_react_agent import MAX_OMI_REACT_ROUNDS, run_omi_react_agent


def test_response_guard_allows_natural_human_drink_reply_without_false_rejection():
    """复现截图场景：自然简称、单瓶折算价、445ml 容量、承接上轮零食品牌都应放行。"""
    products = [
        {
            "product_id": "p_drink_1",
            "brand": "尖叫",
            "title": "尖叫 水溶C100 柠檬味饮料 445ml×15 瓶装 维生素C饮品",
            "price": 89.0,
            "filter_bucket": "primary",
        },
        {
            "product_id": "p_drink_2",
            "brand": "味全",
            "title": "味全每日C100%橙汁高维生素C果汁 NFC非浓缩还原 450ml×12瓶整箱装",
            "price": 49.9,
            "filter_bucket": "primary",
        },
        {
            "product_id": "p_drink_3",
            "brand": "农夫山泉",
            "title": "农夫山泉饮用天然水（含偏硅酸）弱碱性矿泉水560ml*24瓶整箱装",
            "price": 29.9,
            "filter_bucket": "primary",
        },
    ]
    natural_reply = (
        "配刚才的三只松鼠坚果一起吃，我帮你挑了三款不同口味的整箱饮品：\n"
        "想解腻补维C的话，可以选味全每日C橙汁（¥49.90），折合每瓶不到 5 元，口感清爽；"
        "更偏爱柠檬味就选尖叫水溶C100（¥89.00，445ml 一瓶）；"
        "平时日常补水最省心还是农夫山泉天然水（¥29.90），比前两款便宜 20 元以上。"
    )
    state = WorkflowState(
        user_query="想买点喝的",
        intent="recommend",
        retrieved_products=products,
        primary_product_ids=["p_drink_1", "p_drink_2", "p_drink_3"],
        recent_turns=[
            {"role": "user", "content": "我好饿"},
            {"role": "assistant", "content": "推荐了三只松鼠坚果"},
        ],
        structured_retrieval_report={"version": "v9"},
    )
    out = finalize_response(state, natural_reply, ResponseGuard(), cards=products)
    assert state.harness_report["passed"] is True
    assert not state.harness_report.get("fallback_used")
    assert out == natural_reply


def test_response_guard_still_blocks_real_price_and_model_hallucinations():
    """真实造假（虚构型号、篡改标价、医疗宣称）必须继续严格拦截。"""
    products = [
        {"product_id": "p1", "brand": "小米", "title": "小米 Buds A100 蓝牙耳机", "price": 199.9},
    ]
    for bad in (
        "小米 Buds A100 ¥199.90，也可以看看小米 Buds A999",
        "小米 Buds A100 ¥199.90，可以降低血糖",
    ):
        state = WorkflowState(
            user_query="推荐耳机",
            retrieved_products=products,
            primary_product_ids=["p1"],
            structured_retrieval_report={"version": "v9"},
        )
        out = finalize_response(state, bad, ResponseGuard(), cards=products)
        assert state.harness_report["passed"] is False
        assert state.harness_report.get("fallback_used") is True
        assert "¥199.90" in out




def test_omi_react_agent_direct_chitchat_single_llm_turn_with_history():
    """闲聊/情绪场景：0 工具调用，1 次 LLM 直出自然回复，且携带近期多轮历史。"""
    sid = "omi_react_chitchat_01"
    user_id = "guest_react_chitchat"
    buf = get_session_turn_buffer()
    buf.clear(sid, user_id=user_id)
    buf.record_turn(sid, user_id=user_id, user_query="你好", assistant_answer="你好呀，我是欧米！", intent="chitchat")

    captured_messages: list[list[dict]] = []

    async def fake_chat_with_tools(_cap, messages, schemas, system=""):
        captured_messages.append(list(messages))
        assert "cart.add" not in {s["function"]["name"] for s in schemas}
        return {"tool_calls": [], "content": "忙了一天辛苦啦，想看点放松好物还是随便聊聊？"}

    gw = SimpleNamespace(chat_with_tools=fake_chat_with_tools)
    try:
        with patch("app.workflow.omi_react_agent.get_model_gateway", return_value=gw):
            state = asyncio.run(
                run_omi_react_agent(user_query="今天好累", session_id=sid, user_id=user_id, no_response=True)
            )
    finally:
        buf.clear(sid, user_id=user_id)

    assert len(captured_messages) == 1
    assert captured_messages[0][0] == {"role": "user", "content": "你好"}
    assert captured_messages[0][1] == {"role": "assistant", "content": "你好呀，我是欧米！"}
    assert state.answer == "忙了一天辛苦啦，想看点放松好物还是随便聊聊？"
    assert state.intent == "chitchat"


def test_omi_react_agent_uses_final_cards_for_natural_answer():
    calls_made = {"n": 0}

    async def fake_chat_with_tools(_cap, messages, _schemas, system=""):
        calls_made["n"] += 1
        if calls_made["n"] == 1:
            return {
                "tool_calls": [
                    {"id": "tc1", "name": "shopping.search", "args": {"query": "饮料 果汁", "category": "食品饮料"}}
                ],
                "content": "",
            }
        return {
            "tool_calls": [],
            "content": "工具初稿推荐不存在的 A999，售价 ¥999。",
        }

    async def fake_invoke(name, _args, ctx):
        if name == "shopping.search":
            ctx.state.retrieved_products = [
                {
                    "product_id": "p_oj",
                    "brand": "味全",
                    "title": "味全每日C100%橙汁 450ml×12瓶",
                    "price": 49.9,
                    "filter_bucket": "primary",
                },
                {
                    "product_id": "p_water",
                    "brand": "农夫山泉",
                    "title": "农夫山泉饮用天然水 560ml*24瓶",
                    "price": 29.9,
                    "filter_bucket": "primary",
                },
            ]
            ctx.state.structured_retrieval_report = {"version": "v9"}
            return ToolResult(message="找到 2 款饮料")
        return ToolResult(ok=False, error="unexpected")

    spec = SimpleNamespace(
        permission="read",
        category="shopping",
        parameters={"type": "object", "properties": {"query": {"type": "string"}, "category": {"type": "string"}}},
    )
    reg = SimpleNamespace(
        get_optional=lambda n: SimpleNamespace(spec=spec) if n == "shopping.search" else None,
        openai_schemas=lambda llm_only=True: [
            {"type": "function", "function": {"name": "shopping.search", "description": "search", "parameters": spec.parameters}}
        ],
        invoke=fake_invoke,
    )
    gw = SimpleNamespace(chat_with_tools=fake_chat_with_tools)

    async def write_answer(_capability, prompt):
        assert "工具初稿" not in prompt
        assert "[p_oj]" in prompt and "[p_water]" in prompt
        return "想喝清爽一点的可以试试味全每日C橙汁（[[价:1]]）；日常补水选农夫山泉天然水（[[价:2]]）。"

    writer = AsyncMock(side_effect=write_answer)
    with (
        patch("app.workflow.omi_react_agent.MOCK_MODE", False),
        patch("app.workflow.omi_react_agent.get_model_gateway", return_value=gw),
        patch("app.workflow.omi_react_agent.get_tool_registry", return_value=reg),
        patch("app.providers.tools.get_tool_registry", return_value=reg),
        patch("app.agents.response_agent.get_model_gateway", return_value=SimpleNamespace(chat=writer)),
    ):
        state = asyncio.run(run_omi_react_agent(user_query="想买点喝的", session_id="s_drink", no_response=False))

    assert calls_made["n"] == 2
    writer.assert_awaited_once()
    assert state.harness_report["passed"] is True
    assert not state.harness_report.get("fallback_used")
    assert "味全每日C橙汁" in state.answer
    assert "农夫山泉天然水" in state.answer
    assert "¥49.90" in state.answer and "¥29.90" in state.answer
    assert state.primary_product_ids == ["p_oj", "p_water"]


def test_omi_react_agent_hard_round_cap_prevents_infinite_loop():
    """即使模型每轮都发不同搜索词，循环也严格受 MAX_OMI_REACT_ROUNDS 上限保护。"""
    step = {"i": 0}

    async def endless(_cap, _msgs, _schemas, system=""):
        step["i"] += 1
        return {
            "tool_calls": [{"id": f"c{step['i']}", "name": "shopping.search", "args": {"query": f"词_{step['i']}"}}],
            "content": "",
        }

    spec = SimpleNamespace(permission="read", category="shopping", parameters={"type": "object", "properties": {"query": {"type": "string"}}})
    reg = SimpleNamespace(
        get_optional=lambda n: SimpleNamespace(spec=spec) if n == "shopping.search" else None,
        openai_schemas=lambda llm_only=True: [
            {"type": "function", "function": {"name": "shopping.search", "description": "search", "parameters": spec.parameters}}
        ],
        invoke=AsyncMock(return_value=ToolResult(message="0 hits")),
    )
    gw = SimpleNamespace(chat_with_tools=endless)
    with (
        patch("app.workflow.omi_react_agent.MOCK_MODE", False),
        patch("app.workflow.omi_react_agent.get_model_gateway", return_value=gw),
        patch("app.workflow.omi_react_agent.get_tool_registry", return_value=reg),
        patch("app.providers.tools.get_tool_registry", return_value=reg),
    ):
        state = asyncio.run(run_omi_react_agent(user_query="永不收敛", session_id="s_cap", no_response=True))

    assert step["i"] == MAX_OMI_REACT_ROUNDS
    assert state.round_no == MAX_OMI_REACT_ROUNDS

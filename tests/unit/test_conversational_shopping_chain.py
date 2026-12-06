"""多轮自然对话与导购全链路回归测试。

覆盖核心真实场景（「你好 → 我好饿 → 要」等）：
1. 游客模式拥有按 session_id 隔离的短期会话记忆（不失忆、不落库）；
2. Router 异步读取上下文、保留 user_query 原话并正式产出 rewritten_query；
3. 「我好饿」不再被硬编码规则强锁成 chitchat，而是识别食品饮料需求；
4. 上轮欧米发问后，用户回复「要」能精准提取检索词并透传到 ToolRuntime.run_normal_search；
5. 无上下文孤立发「要」走暖心澄清引导，不再返回冷冰冰的空检索报错；
6. 第 2 轮闲聊携带 recent_turns，Prompt 显式禁止重复自我介绍；
7. V9 检索遇到过严 sub_category/category 零命中时自动放宽重试。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agents.router_agent import RouterAgent, _extract_search_phrase_from_question
from app.context.conversation_assembler import ConversationContextAssembler
from app.framework.tools.protocols import ToolResult
from app.prompts.agent_prompts import build_chitchat_prompt
from app.schemas.workflow import RetrievalPlan, WorkflowState
from app.services.session_turn_buffer import extract_pending_question, get_session_turn_buffer
from app.verification.response_delivery import finalize_response
from app.verification.response_guard import ResponseGuard
from app.workflow.react.runtime import ToolRuntime


def test_extract_search_phrase_from_pending_question():
    q = "要不要我帮你看看方便速食或者解馋小零食？"
    phrase = _extract_search_phrase_from_question(q)
    assert "方便速食" in phrase
    assert "零食" in phrase
    assert "要不要" not in phrase


def test_guest_short_term_memory_handles_yes_followup():
    """复现并根治「你好 → 我好饿 → 欧米问要不要看速食零食 → 要」游客失忆故障。"""
    buf = get_session_turn_buffer()
    sid = "guest_sess_hungry_01"
    user_id = "guest_hungry_01"
    buf.clear(sid, user_id=user_id)
    try:
        buf.record_turn(
            sid,
            user_id=user_id,
            user_query="你好",
            assistant_answer="你好呀～我是欧米，你的购物智能体！想买什么直接告诉我～",
            intent="chitchat",
        )
        buf.record_turn(
            sid,
            user_id=user_id,
            user_query="我好饿",
            assistant_answer="饿肚子可不行呀，先垫垫肚子～要不要我帮你看看方便速食或者解馋小零食？",
            intent="chitchat",
        )

        snap = buf.get_snapshot(sid, user_id=user_id)
        assert snap["pending_question"] == "要不要我帮你看看方便速食或者解馋小零食？"

        # 第 3 轮游客只回一个「要」：Router 必须承接上轮问句，保留原话并写入 rewritten_query
        state = WorkflowState(session_id=sid, user_id=user_id, user_query="要")
        fake_llm = AsyncMock(return_value={
            "intent": "recommend",
            "category": "食品饮料",
            "rewritten_query": "方便速食 零食",
        })
        with patch("app.agents.router_agent.aunderstand_query", fake_llm):
            out = asyncio.run(RouterAgent().execute(state))

        assert out.intent == "recommend"
        assert out.user_query == "要"  # 原话不可被篡改
        assert out.constraints.category == "食品饮料"
        assert out.retrieval_plan.rewritten_query == "方便速食 零食"
        assert not out.needs_clarification
        assert len(out.recent_turns) >= 4

        # 下游 ToolRuntime.run_normal_search 必须拿着 rewritten_query 去搜，绝不是单字「要」
        captured: list[str] = []

        async def fake_invoke(_name, args, _ctx):
            captured.append(args["query"])
            return ToolResult(message="找到 3 款速食零食")

        reg = SimpleNamespace(
            get_optional=lambda _n: SimpleNamespace(spec=SimpleNamespace(permission="read", parameters={})),
            invoke=fake_invoke,
        )
        with patch("app.providers.tools.get_tool_registry", return_value=reg):
            asyncio.run(ToolRuntime.run_normal_search(out))

        assert captured == ["方便速食 零食"]
    finally:
        buf.clear(sid, user_id=user_id)


def test_hungry_query_is_recognized_as_food_recommendation():
    """「我好饿」不再被硬编码规则锁死为闲聊，而是直接识别为食品饮料消费诉求。"""
    state = WorkflowState(session_id="guest_hungry_direct", user_query="我好饿", mode="lite")
    out = asyncio.run(RouterAgent().execute(state))
    assert out.intent == "recommend"
    assert out.constraints.category == "食品饮料"
    assert "速食" in out.retrieval_plan.rewritten_query or "零食" in out.retrieval_plan.rewritten_query


def test_standalone_yes_without_context_triggers_warm_clarification():
    """无任何上下文时孤立发「要」，走澄清引导，绝不空跑检索报死板错误。"""
    sid = "guest_empty_yes"
    state = WorkflowState(session_id=sid, user_query="要")
    out = asyncio.run(RouterAgent().execute(state))

    assert out.needs_clarification is True
    assert "想看哪一类" in out.clarification_question

    final = finalize_response(out, out.clarification_question, ResponseGuard(), cards=[])
    assert final == out.clarification_question
    assert "暂时没有找到符合条件的商品" not in final


def test_chitchat_prompt_forbids_repeated_self_intro_after_first_turn():
    first_prompt = build_chitchat_prompt("你好")
    assert "简短介绍" in first_prompt

    second_prompt = build_chitchat_prompt(
        "今天有点累",
        recent_turns=[
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好呀～我是欧米，你的购物智能体！"},
        ],
    )
    assert "最近对话记录" in second_prompt
    assert "绝对不要再重复" in second_prompt


def test_answer_context_includes_rewritten_query_and_guest_recent_turns():
    state = WorkflowState(
        user_query="要",
        intent="recommend",
        retrieval_plan=RetrievalPlan(rewritten_query="方便速食 零食"),
        recent_turns=[
            {"role": "user", "content": "我好饿"},
            {"role": "assistant", "content": "要不要我帮你看看方便速食或者解馋小零食？"},
        ],
    )
    ctx = asyncio.run(ConversationContextAssembler().assemble(state))
    assert "方便速食 零食" in ctx.text
    assert "[最近完整对话]" in ctx.text
    assert "我好饿" in ctx.text


def test_v9_retriever_relaxes_strict_filters_on_zero_chunk_hits():
    """V9 检索在带 sub_category / category 精确过滤 0 命中时，自动放宽过滤重试避免假性零召回。"""
    from app.retrieval.tool_chunk_retriever_v9 import ToolChunkRetrieverV9

    calls: list[dict] = []

    def fake_query_chunks(_vec, _query, filters, _hybrid):
        calls.append(dict(filters))
        if filters.get("sub_category") is None and filters.get("category") is None:
            return [{
                "product_id": "P_FOOD_1",
                "score": 0.9,
                "payload": {"product_id": "P_FOOD_1", "chunk_type": "identity", "text": "自热火锅 方便速食"},
                "chunk_type": "identity",
            }]
        return []

    fake_product = SimpleNamespace(
        product_id="P_FOOD_1",
        title="海底捞自热小火锅",
        brand="海底捞",
        category="食品饮料",
        sub_category="方便食品",
        base_price=39.9,
        image_path="",
        skus=[],
        image_urls=[],
        rag_knowledge=None,
    )
    repo = SimpleNamespace(
        get_sub_categories=lambda _cat: ["速食/自热"],
        get_by_id=lambda pid: fake_product if pid == "P_FOOD_1" else None,
    )
    gw = SimpleNamespace(embed=AsyncMock(return_value=[[0.1] * 1024]))
    filterer = SimpleNamespace(
        filter=AsyncMock(return_value={
            "primary": [{"product_id": "P_FOOD_1", "reason": "适合解饿", "evidence_types": ["identity"]}],
            "alternative": [],
            "conditional": [],
            "exclude": [],
            "missing_group": "",
            "status": "model",
        })
    )
    retriever = ToolChunkRetrieverV9(repo=repo, gateway=gw, filterer=filterer)
    with (
        patch.object(retriever, "_vector_dimension_matches", return_value=True),
        patch.object(retriever, "_query_chunks", side_effect=fake_query_chunks),
        patch.object(retriever, "_rerank", new=AsyncMock(side_effect=lambda _q, cands: cands)),
    ):
        res = asyncio.run(
            retriever._search_once(
                query="方便速食 零食",
                plan=RetrievalPlan(category="食品饮料", sub_category="速食/自热"),
                constraints={"category": "食品饮料", "sub_category": "速食/自热"},
                intent="recommend",
                top_k=5,
                signature="sig_test",
            )
        )

    assert len(calls) == 3  # 原过滤 -> 放宽 sub_category -> 放宽 category
    assert [p["product_id"] for p in res["products"]] == ["P_FOOD_1"]


def test_extract_pending_question_handles_tilde_separator():
    ans = "饿肚子可不行呀，先垫垫肚子～要不要我帮你看看方便速食或者解馋小零食？"
    assert extract_pending_question(ans) == "要不要我帮你看看方便速食或者解馋小零食？"


def test_sse_guest_three_turns_hello_hungry_yes():
    """真实 SSE 端到端验证：游客同一 session_id 连续发送「你好 → 我好饿 → 要」。"""
    import json
    from fastapi.testclient import TestClient
    from app.core.identity import create_guest_identity
    from app.main import app

    sid = "e2e_guest_hungry_chain"
    actor, token, _ = create_guest_identity()
    client = TestClient(app, headers={"X-Guest-Token": token})

    def _ask(message: str) -> dict:
        with client.stream("POST", "/api/recommend/stream", json={"session_id": sid, "message": message}) as resp:
            assert resp.status_code == 200
            raw = "".join(resp.iter_text())
        results = []
        for block in raw.split("\n\n"):
            lines = block.strip().splitlines()
            if len(lines) >= 2 and lines[0] == "event: result" and lines[1].startswith("data: "):
                results.append(json.loads(lines[1][6:]))
        assert results
        return results[-1]

    try:
        r1 = _ask("你好")
        assert r1["answer"]

        r2 = _ask("我好饿")
        # 「我好饿」已直接识别为食品饮料消费需求，不再硬锁闲聊或返回死板错误
        assert r2["answer"]
        assert "暂时没有找到符合条件的商品" not in r2["answer"]

        # 再模拟一次上轮欧米发问后用户回「要」的场景：确保短期记忆把「要」承接为真实食品检索
        get_session_turn_buffer().record_turn(
            sid,
            user_id=actor.user_id,
            user_query="有点嘴馋",
            assistant_answer="想垫垫肚子呀～要不要我帮你看看方便速食或者解馋小零食？",
            intent="chitchat",
        )
        r3 = _ask("要")
        assert r3["answer"]
        assert "暂时没有找到符合条件的商品" not in r3["answer"]
        assert r3["products"], "承接上轮问句后应返回真实商品卡片而非空结果"
    finally:
        get_session_turn_buffer().clear(sid, user_id=actor.user_id)


def test_short_term_memory_isolated_by_identity_and_conversation():
    from app.services.session_turn_buffer import SessionTurnBuffer

    buffer = SessionTurnBuffer()
    buffer.record_turn(
        "shared-session", user_id="buyer-one", conversation_id="conversation-a",
        user_query="找通勤耳机", assistant_answer="你想看蓝色的吗？",
    )
    assert buffer.get_snapshot("shared-session", user_id="buyer-one", conversation_id="conversation-a")[
        "last_query"
    ] == "找通勤耳机"
    assert not buffer.get_snapshot("shared-session", user_id="buyer-two", conversation_id="conversation-a")
    assert not buffer.get_snapshot("shared-session", user_id="buyer-one", conversation_id="conversation-b")
    assert not buffer.get_snapshot("shared-session", user_id="", conversation_id="conversation-a")


def test_product_detail_and_exact_image_reach_shopping_intent_for_guest(monkeypatch):
    import json
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.agent_stream import router
    from app.services.chat_shopping_intent import ShoppingIntent

    product = SimpleNamespace(product_id="P1", title="蓝杯", base_price=25)
    monkeypatch.setattr(
        "app.repositories.product_repo.get_product_repo",
        lambda: SimpleNamespace(get_by_id=lambda product_id: product if product_id == "P1" else None),
    )
    calls = []
    visual_calls = []

    async def interpret(message, context):
        reference = "image" if "图" in message else "focus"
        assert context["products"][reference]["title"] == "蓝杯"
        calls.append(reference)
        return ShoppingIntent(action="cart.add", product=[reference])

    async def visual(state):
        visual_calls.append(state.image_url)
        state.visual_result = {"product_name": "蓝杯"}
        state.product_resolution = {"match_type": "exact_product"}
        state.resolved_product_ids = ["P1"]
        return state

    monkeypatch.setattr("app.workflow.graph._node_visual", visual)
    monkeypatch.setattr("app.services.chat_shopping_router.understand_shopping_turn", interpret)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        for body in (
            {"message": "就它吧，替我留一件", "mode": "product_focused_analysis", "target_product_id": "P1"},
            {"message": "图里这个帮我留一件", "image_url": "/test-image.png"},
        ):
            response = client.post("/api/recommend/stream", json=body)
            block = next(part for part in response.text.split("\n\n") if part.startswith("event: result\n"))
            result = json.loads(block.split("data: ", 1)[1])
            assert result["requires_login"] and result["shop_status"] == "rejected"
    assert calls == ["focus", "image"]
    assert visual_calls == ["/test-image.png"]

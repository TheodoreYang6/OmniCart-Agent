"""纯血受控 Omi ReAct Agent（基于深度思考 ReAct 精简重构的唯一导购大脑）。

核心理念：让大模型真正掌握自然对话与只读工具决策权，同时由服务端掌握事实、卡片、预算与写权限。

对比旧版多轨叠加架构，本引擎砍掉了全部冗余中间 LLM 层：
- 不再前置调 Router LLM / prepare QU LLM / _make_plan LLM；
- 直接把原生多轮对话历史（登录走 PG，游客走 SessionTurnBuffer）+ 上轮商品 ID 摘要 +
  视觉线索（有图先跑 1 次幂等 visual）喂给 ReAct 大脑；
- 闲聊/情绪/澄清：0 工具调用，1 次 LLM 直接自然人话回复；
- 常规/多目标/对比/单品深挖：1~3 轮受控只读工具调用（经 ToolPolicy + ToolRuntime），
  工具结果自动沉淀为可信商品卡与评分简报；
- 交易写操作（加购/改数量/下单/支付）物理隔离在本引擎之外，仍由 chat_shopping_router 确认流处理。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.config import MOCK_MODE
from app.framework.blackboard import Blackboard, reset_current_board, set_current_board
from app.model_gateway.gateway import get_model_gateway
from app.observability.request_context import ensure_trace_id
from app.prompts.agent_prompts import OMI_REACT_SYSTEM
from app.providers.tools import get_tool_registry
from app.schemas.workflow import WorkflowState
from app.services.recommendation_brief import build_recommendation_brief
from app.services.session_turn_buffer import get_session_turn_buffer
from app.workflow.graph import _node_decision, _node_evidence_check, _node_reranker, _node_visual
from app.workflow.react.common import trace
from app.workflow.react.runtime import ToolPolicy, ToolRuntime
from app.workflow.react.standard.reasoning import backfill_assistant_message, call_signature

logger = logging.getLogger(__name__)

__all__ = ["MAX_OMI_REACT_ROUNDS", "is_clean_natural_answer", "run_omi_react_agent"]

MAX_OMI_REACT_ROUNDS = 3
_MEMORY_TIMEOUT_S = 1.5

# 纯血 ReAct 大脑只允许调用只读导购与只读状态查询工具；写操作严禁下放。
_OMI_READ_TOOLS = frozenset({
    "shopping.search",
    "shopping.product_dossier",
    "shopping.detail",
    "shopping.compare",
    "shopping.check_inventory",
    "cart.view",
    "order.list",
    "preference.list",
})

# 拦截少数模型在自然回答里误吐内部思考独白或系统词
_SCRATCHPAD_PATTERNS = re.compile(
    r"(?:让我回顾一下|我已经检索到|根据工具返回|工具调用|检索管线|scratchpad|候选列表|\[工具)"
)

StageCallback = Callable[[str], Awaitable[None]]


def _omi_tool_schemas() -> list[dict]:
    registry = get_tool_registry()
    return [
        schema
        for schema in registry.openai_schemas(llm_only=True)
        if schema.get("function", {}).get("name") in _OMI_READ_TOOLS
    ]


def _clean_markdown(text: str) -> str:
    """去掉模型习惯性输出的 Markdown 星号/井号，保持纯文本自然排版。"""
    cleaned = (text or "").replace("**", "").replace("### ", "").replace("## ", "").replace("# ", "")
    cleaned = re.sub(r"^\s*[-*]\s+", "", cleaned, flags=re.MULTILINE)
    return cleaned.strip()


def is_clean_natural_answer(text: str) -> bool:
    """判断 ReAct 模型直出的自然回复是否可直接交付（无内部独白/非空）。"""
    cleaned = _clean_markdown(text)
    if len(cleaned) < 6:
        return False
    if _SCRATCHPAD_PATTERNS.search(cleaned):
        return False
    return True


async def _load_conversation_context(state: WorkflowState) -> tuple[list[dict], dict[str, Any]]:
    """统一加载近期多轮消息与轻量上下文（登录走 PG 异步，游客走 SessionTurnBuffer）。"""
    if state.chat_context is not None:
        state.recent_turns = state.chat_context["recent"]
        return state.recent_turns, state.chat_context["snapshot"]
    turns: list[dict] = []
    snapshot: dict[str, Any] = {}

    if state.conversation_id and state.user_id:
        try:
            from app.repositories.conversation_repo import get_conversation_repo
            from app.services.conversation_service import get_conversation_service

            repo = get_conversation_repo()
            svc = get_conversation_service()
            snap_res, msg_rows = await asyncio.gather(
                svc.aget_context_projection(state.conversation_id, user_id=state.user_id),
                repo.alist_messages(state.conversation_id, limit=8, user_id=state.user_id),
                return_exceptions=True,
            )
            if isinstance(snap_res, dict):
                snapshot = snap_res
            if isinstance(msg_rows, list):
                for row in msg_rows:
                    role = getattr(row, "role", "")
                    content = str(getattr(row, "content", "") or "").strip()
                    if role in ("user", "assistant") and content:
                        turns.append({"role": role, "content": content[:320]})
        except Exception as exc:  # noqa: BLE001
            logger.debug("omi_react pg history load skipped: %s", exc)

    # 游客或 PG 尚无历史时，读进程内短期会话缓冲
    if state.session_id:
        buf_snap = get_session_turn_buffer().get_snapshot(
            state.session_id, user_id=state.user_id, conversation_id=state.conversation_id,
        )
        if buf_snap:
            if not snapshot:
                snapshot = buf_snap
            elif not snapshot.get("last_products") and buf_snap.get("last_products"):
                snapshot["last_products"] = buf_snap["last_products"]
            if not turns and isinstance(buf_snap.get("messages"), list):
                turns = list(buf_snap["messages"])[-8:]

    # 去掉末尾重复的当前用户消息（刚刚落库的用户消息不要重复注入两遍）
    current = (state.user_query or "").strip()
    if turns and turns[-1].get("role") == "user" and turns[-1].get("content", "").strip() == current:
        turns = turns[:-1]

    state.recent_turns = turns[-6:]
    return turns[-6:], snapshot


async def _recall_preferences(state: WorkflowState) -> list[dict]:
    if not state.user_id:
        return []
    try:
        from app.providers.memory import recall_used_memories

        return await asyncio.wait_for(
            recall_used_memories(
                user_id=state.user_id,
                query=state.user_query,
                category=state.constraints.category or "",
                conversation_id=state.conversation_id or "",
            ),
            timeout=_MEMORY_TIMEOUT_S,
        )
    except Exception:  # noqa: BLE001
        return []


def _build_turn_notes(state: WorkflowState, snapshot: dict[str, Any]) -> str:
    """把结构化商品 ID、图片线索、用户偏好浓缩成极短背景注记，不污染自然对话历史。"""
    notes: list[str] = []

    if state.visual_result and isinstance(state.visual_result, dict):
        v = state.visual_result
        bits = [
            f"{label}:{v.get(k)}"
            for k, label in (("brand", "品牌"), ("product_name", "品名"), ("model", "型号"),
                             ("specs", "规格"), ("category", "品类"), ("sub_category", "细类"))
            if v.get(k)
        ]
        if bits:
            notes.append("[图片识别] " + "，".join(bits))
        if state.resolved_product_ids:
            notes.append("[图片匹配商品ID] " + ", ".join(state.resolved_product_ids[:3]))

    last_products = snapshot.get("last_products") or []
    if last_products:
        items = []
        for idx, p in enumerate(last_products[:10], 1):
            if isinstance(p, dict) and p.get("product_id"):
                items.append(
                    f"#{idx}[{p['product_id']}] {p.get('brand', '')}{str(p.get('title', ''))[:24]} ¥{p.get('price', '')}"
                )
        if items:
            notes.append("[上轮展示商品（用于指代如“第二款/刚才那个”）] " + "；".join(items))

    if state.used_memories:
        pref_lines = [str(m.get("summary") or m.get("content") or "")[:60] for m in state.used_memories[:3] if isinstance(m, dict)]
        pref_lines = [line for line in pref_lines if line]
        if pref_lines:
            notes.append("[用户长期偏好] " + "；".join(pref_lines))

    if state.context_prompt:
        notes.append("[补充上下文] " + state.context_prompt[:240])

    return "\n".join(notes)


def _init_react_budget(state: WorkflowState) -> None:
    """为纯血 ReAct 配置清晰、不可绕过的只读工具硬预算。"""
    state.allow_tool_writes = False
    state.tool_runtime_mode = "omi_react"
    state.mode = "max"
    state.tool_budget = {
        "limits": {
            "llm_turns": MAX_OMI_REACT_ROUNDS,
            "shopping.search": 4,
            "shopping.compare": 1,
            "shopping.product_dossier": 2,
        },
        "used": {},
    }


async def run_omi_react_agent(
    user_query: str,
    image_url: str | None = None,
    session_id: str = "",
    user_id: str = "",
    conversation_id: str = "",
    enable_checkpoint: bool = False,
    prefill_state: WorkflowState | None = None,
    context_prompt: str = "",
    no_response: bool = False,
    fast_mode: bool = False,
    use_cache: bool = True,
    mode: str = "",
    on_stage: StageCallback | None = None,
) -> WorkflowState:
    """运行纯血受控 Omi ReAct Agent（统一主引擎，兼容 run_workflow 调用签名）。"""
    _ = (enable_checkpoint, use_cache)
    t_start = time.perf_counter()
    ensure_trace_id(session_id)

    # 快速模式（lite）不走多轮 LLM，保持兼容降级到统一自适应轻路径
    if fast_mode or mode == "lite":
        from app.workflow.adaptive_agent import run_adaptive_workflow

        return await run_adaptive_workflow(
            user_query=user_query,
            image_url=image_url,
            session_id=session_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prefill_state=prefill_state,
            context_prompt=context_prompt,
            no_response=no_response,
            fast_mode=True,
            use_cache=False,
            mode="lite",
        )

    state = prefill_state if prefill_state is not None else WorkflowState()
    state.session_id = session_id or state.session_id
    state.user_id = user_id or state.user_id
    state.conversation_id = conversation_id or state.conversation_id
    state.user_query = user_query
    state.image_url = image_url
    state.context_prompt = context_prompt
    _init_react_budget(state)

    bb_token = set_current_board(Blackboard())
    try:
        # 1. 并行轻量 Preflight：视觉识图（有图才跑）+ 多轮历史加载 + 长期偏好召回
        visual_task = _node_visual(state) if state.image_url else asyncio.sleep(0)
        history_task = _load_conversation_context(state)
        pref_task = _recall_preferences(state)
        _, (recent_turns, snapshot), memories = await asyncio.gather(visual_task, history_task, pref_task)
        state.used_memories = memories or []
        # 将上轮展示的商品 ID 纳入本轮可查档案的受信任白名单（支持“第二款怎么样”直接调 product_dossier）
        prior_pids = [
            str(p.get("product_id"))
            for p in (snapshot.get("last_products") or [])
            if isinstance(p, dict) and p.get("product_id")
        ]
        if prior_pids:
            state.resolved_product_ids = list(dict.fromkeys([*(state.resolved_product_ids or []), *prior_pids]))

        # 2. 组装原生多轮 OpenAI messages
        messages: list[dict[str, Any]] = []
        for turn in recent_turns:
            messages.append({"role": turn["role"], "content": turn["content"]})

        notes = _build_turn_notes(state, snapshot)
        current_user_content = f"{notes}\n\n{user_query}" if notes else user_query
        messages.append({"role": "user", "content": current_user_content})
        state.messages = messages

        # 3. 纯血受控 ReAct 循环（最多 MAX_OMI_REACT_ROUNDS 轮）
        gateway = get_model_gateway()
        schemas = _omi_tool_schemas()
        used_any_tool = False

        for round_idx in range(1, MAX_OMI_REACT_ROUNDS + 1):
            state.round_no = round_idx
            t_llm = time.perf_counter()
            choice = await gateway.chat_with_tools(
                "omi_react",
                state.messages,
                schemas,
                system=OMI_REACT_SYSTEM,
            )
            llm_ms = round((time.perf_counter() - t_llm) * 1000)
            calls = (choice or {}).get("tool_calls") or []
            content = str((choice or {}).get("content") or "")

            if not calls:
                if state.retrieved_products:
                    trace(state, "omi_conclude", "商品检索结束", latency_ms=llm_ms)
                    break
                cleaned = _clean_markdown(content)
                if is_clean_natural_answer(cleaned):
                    state.answer_draft = cleaned
                    state.answer = cleaned
                trace(state, "omi_conclude", cleaned[:80] or "(empty)", latency_ms=llm_ms)
                break

            # 防重复工具调用死循环
            sig = call_signature(calls)
            if sig in state.call_signatures:
                trace(state, "omi_stop_repeat", f"round={round_idx} repeated call", latency_ms=llm_ms)
                break
            state.call_signatures.append(sig)

            # 实时外显用户友好阶段
            if on_stage is not None:
                tool_names = {str(c.get("name") or "") for c in calls}
                if "shopping.compare" in tool_names:
                    await on_stage("comparing")
                else:
                    await on_stage("searching")

            backfill_assistant_message(state, calls, content)
            # 清除上一轮 _apply_stop_policy 可能写入的 transition，确保受控预算由本循环统一判定
            state.transition = ""
            state.tool_runtime_stop_reason = ""
            await ToolRuntime.execute_batch(state, calls)
            used_any_tool = True

            # 只有已知任务范围完成才提前收敛。单次搜索有候选时，模型仍可能需要搜索另一个独立目标。
            if MOCK_MODE or (state.retrieved_products and state.tool_runtime_stop_reason in {
                "已达到检索预算", "单品档案已完成", "已覆盖全部检索分组",
            }):
                break

        # 4. 补全意图标记与可信商品卡收敛（有商品才跑精排/评分/简报）
        if state.retrieved_products:
            state.intent = state.intent or "recommend"
            state = await _node_reranker(state)
            state = _node_evidence_check(state)
            state = await _node_decision(state)
            state.answer = ""
        elif any(entry.get("name") == "shopping.search" for entry in state.tool_ledger):
            state.intent = state.intent or "recommend"
            state.answer = ""
        elif not used_any_tool:
            state.intent = state.intent or "chitchat"

        # 5. 非流式调用方（如 /api/recommend/v2）确保 state.answer 就绪并经过精准 Guard
        if not no_response:
            from app.verification.response_delivery import finalize_response
            from app.workflow.graph import _guard, get_response_agent

            cards, _ = build_recommendation_brief(state)
            if not state.answer:
                state = await get_response_agent().execute(state)
            finalize_response(state, state.answer or "", _guard, cards=cards)

        state.timing["omi_react_total_ms"] = round((time.perf_counter() - t_start) * 1000)
        return state
    finally:
        reset_current_board(bb_token)

"""Plan-First 自适应受控 Agent（Unified Adaptive Shopping Agent）。

将原先割裂的「普通模式（Planner + Supervisor 流水线）」与「深度思考模式（独立 ReAct 图）」
收敛为唯一一条受控状态图：

    visual (幂等)
      → router (唯一一次意图/约束/sub_queries 理解 + 长期记忆召回)
      ─[chitchat / clarify]→ (response → guard → END | END)
      ─[shop]→ seed_execute (确定性首步：0 次工具选择 LLM，吸收普通模式的极速与精准)
      → reranker
      → evidence_check
      → sufficiency_gate (0 LLM 自适应门控：~80% 常规请求直接收敛)
         ├─ [sufficient] → decision → (response → guard → END | END)
         └─ [refine]     → adaptive_refine (1~2 轮受控工具补查，吸收深度思考的弹性)
                         → post_refine_check → decision → (response → guard → END | END)

核心保证：
1. 快路径零额外 LLM 往返，速度 ≥ 原普通模式；
2. 零结果、多目标缺组、对比不全、高风险证据不足时自动进入受控补查，无需用户手动切开关；
3. 补查循环严格只读（allow_tool_writes=False），工具调用全部经由 ToolPolicy + ToolRuntime 审计、去重、限额；
4. 与既有 RecommendationBrief / ConversationContextAssembler / ResponseGuard 共享同一交付事实源。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from langgraph.graph import END, StateGraph

from app.core.cache import cached, make_key
from app.core.config import ENABLE_AGENT_LOOP, REDIS_CACHE_TTL_WORKFLOW
from app.framework.blackboard import Blackboard, reset_current_board, set_current_board
from app.framework.orchestration.planner import extract_compare_targets
from app.framework.tools import ToolContext
from app.observability.request_context import ensure_trace_id
from app.providers.tools import get_tool_registry
from app.schemas.workflow import WorkflowState
from app.workflow.graph import (
    _guard,
    _node_compare_retrieval,
    _node_decision,
    _node_evidence_check,
    _node_guard,
    _node_multi_query_retrieval,
    _node_reranker,
    _node_response,
    _node_retrieval,
    _node_router,
    _node_visual,
    _traced,
)
from app.workflow.react.common import trace
from app.workflow.react.runtime import ToolPolicy, ToolRuntime, runtime_context_summary
from app.workflow.react.standard.reasoning import backfill_assistant_message, call_signature

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_ADAPTIVE_REFINE_ROUNDS",
    "evaluate_sufficiency_gaps",
    "build_adaptive_workflow",
    "get_adaptive_workflow",
    "run_adaptive_workflow",
]

MAX_ADAPTIVE_REFINE_ROUNDS = 2

# 自适应补查只允许调用只读导购与上下文查询工具；所有交易写操作必须走 chat_shopping_router 确认流。
_REFINE_READ_TOOLS = frozenset({
    "shopping.search",
    "shopping.detail",
    "shopping.product_dossier",
    "shopping.compare",
    "shopping.check_inventory",
    "order.list",
    "preference.list",
})

_REFINE_SYSTEM = (
    "你是欧米购物智能体的自适应核验与补查助手。确定性首轮检索已完成，但系统检测到以下待补齐缺口。\n"
    "请严格遵守以下规则：\n"
    "1. 只针对下方列出的具体缺口调用最少量的只读工具（优先换更通用词/放宽过严修饰词补搜，或对已有候选做对比/详情核验）；\n"
    "2. 严禁重复已执行的等价搜索，严禁调用任何加购、下单或修改类写操作；\n"
    "3. 如果当前信息已经足以诚实回复用户，或者确实无更多可查线索，直接输出简短结论，不要调用任何工具。"
)

_ALTERNATIVE_WORDS = ("对比", "替代", "同类", "更好选择", "其他选择", "横向")


def _group_product_ids(group: Any) -> list[str]:
    if isinstance(group, dict):
        return [str(pid) for pid in (group.get("product_ids") or []) if pid]
    return [str(pid) for pid in (getattr(group, "product_ids", None) or []) if pid]


def _group_role(group: Any) -> str:
    if isinstance(group, dict):
        return str(group.get("role") or group.get("query") or group.get("group_id") or "")
    return str(getattr(group, "role", "") or getattr(group, "query", "") or getattr(group, "group_id", ""))


def evaluate_sufficiency_gaps(state: WorkflowState) -> list[str]:
    """纯确定性自适应门控（0 LLM 调用）：判断是否需要唤醒受控补充循环。

    返回缺口标签列表；为空表示首步结果已经足够，直接进入 Decision 交付。
    """
    if not ENABLE_AGENT_LOOP:
        return []
    if state.mode == "lite":
        return []
    if state.intent in {"chitchat", "knowledge"} or state.needs_clarification:
        return []

    query = state.user_query or ""
    wants_alternative = any(word in query for word in _ALTERNATIVE_WORDS)

    # 精确锁定单品且已建立档案，且用户没有要求对比或替代品 → 直接交付，不做泛检索补查
    if state.retrieval_scope == "exact_product" and not wants_alternative:
        if state.focus_product_id and state.focus_product_id in (state.product_dossiers or {}):
            return []
        if len(state.resolved_product_ids or []) > 1 and state.retrieved_products:
            return []

    # 锁定同系列且已有候选，且未要求替代品 → 直接交付
    if state.retrieval_scope == "product_family" and state.retrieved_products and not wants_alternative:
        return []

    gaps: list[str] = []
    products = state.retrieved_products or []

    # 缺口 1：零候选（放宽条件或换词补搜）
    if not products:
        gaps.append("empty_candidates")

    # 缺口 2：多目标需求存在空组/失败组
    groups = state.retrieval_groups or []
    if len(groups) > 1:
        missing_roles = [_group_role(g) for g in groups if not _group_product_ids(g)]
        if missing_roles:
            gaps.append("missing_group")

    # 缺口 3：对比意图已有 >=2 候选，但尚未做过显式工具对比
    if state.intent == "compare" and len(products) >= 2:
        already_compared = any(
            item.get("name") == "shopping.compare" and item.get("status") == "success"
            for item in (state.tool_ledger or [])
        )
        if not already_compared:
            gaps.append("compare_incomplete")

    # 缺口 4：高风险/兼容性/替代核查场景，且证据充足性检查未通过
    if (
        products
        and state.intent in {"risk_check", "compatibility_check", "alternative"}
        and state.sufficiency_report
        and not state.sufficiency_report.get("sufficient", True)
    ):
        gaps.append("insufficient_evidence")

    return gaps


def _route_after_router(state: WorkflowState) -> str:
    """Router 后分流：闲聊或需澄清直接跳到交付，避免无意义的检索与补查。"""
    if state.needs_clarification:
        return "deliver"
    if state.intent == "chitchat" and not state.image_url:
        return "deliver"
    return "seed_execute"


def _route_after_gate(state: WorkflowState) -> str:
    """自适应门控路由（纯函数，只读 state.adaptive_gaps）。"""
    return "adaptive_refine" if state.adaptive_gaps else "decision"


async def _node_seed_execute(state: WorkflowState) -> WorkflowState:
    """确定性首步执行（0 次工具选择 LLM），吸收普通模式的极速与精准。"""
    t0 = time.perf_counter()
    state.allow_tool_writes = False
    intent = state.intent or "recommend"

    # 复购意图：先确定性读取最近订单回填上下文，再继续检索同类/同款
    if intent == "replenish" and state.user_id:
        try:
            ctx = ToolContext(
                user_id=state.user_id,
                session_id=state.session_id,
                conversation_id=state.conversation_id,
                args_raw=state.user_query,
                state=state,
            )
            res = await get_tool_registry().invoke("order.list", {}, ctx)
            if res.message:
                state.context_prompt = (state.context_prompt or "") + f"\n[历史订单参考]\n{res.message[:400]}"
        except Exception as exc:  # noqa: BLE001 — 历史订单不可用不阻断检索
            logger.debug("adaptive seed order.list skipped: %s", exc)

    # 对比多目标 / 多子目标 / 常规单目标分别走对应的确定性检索批次
    compare_targets = extract_compare_targets(state.user_query) if intent == "compare" else []
    if compare_targets:
        state.plan = {**(state.plan or {}), "meta": {**((state.plan or {}).get("meta") or {}), "compare_targets": compare_targets}}
        state = await _node_compare_retrieval(state)
    elif len(state.retrieval_plan.sub_queries or []) >= 2:
        state = await _node_multi_query_retrieval(state)
    else:
        state = await _node_retrieval(state)

    state.timing["seed_execute_ms"] = round((time.perf_counter() - t0) * 1000)
    return state


async def _node_sufficiency_gate(state: WorkflowState) -> WorkflowState:
    """0 LLM 自适应充足性门控：记录缺口并决定是否需要唤醒受控补充循环。"""
    t0 = time.perf_counter()
    gaps = evaluate_sufficiency_gaps(state)
    state.adaptive_gaps = gaps
    elapsed = round((time.perf_counter() - t0) * 1000)
    trace(
        state,
        "sufficiency_gate",
        f"gaps={gaps}" if gaps else "sufficient -> fast path",
        latency_ms=elapsed,
        status="success",
    )
    state.timing["sufficiency_gate_ms"] = elapsed
    return state


def _refine_tool_schemas() -> list[dict]:
    registry = get_tool_registry()
    return [
        schema
        for schema in registry.openai_schemas(llm_only=True)
        if schema.get("function", {}).get("name") in _REFINE_READ_TOOLS
    ]


def _build_refine_prompt(state: WorkflowState, gaps: list[str]) -> str:
    gap_descriptions = {
        "empty_candidates": "首轮检索未命中任何商品，请放宽过严修饰词或换更常见的品类/属性词补搜一次。",
        "missing_group": "多目标需求中存在空结果分组，请仅针对缺失分组补搜一次。",
        "compare_incomplete": "用户要求对比商品，当前已有候选但未做结构化对比，请调用 shopping.compare 对候选进行横向对比。",
        "insufficient_evidence": "当前高关注度/风险核查场景证据不足，请针对已有候选补充查询详情、FAQ 或评价证据。",
    }
    lines = [f"[用户原话] {state.user_query}"]
    lines.append("[待补齐缺口]\n" + "\n".join(f"- {g}: {gap_descriptions.get(g, g)}" for g in gaps))

    groups = state.retrieval_groups or []
    if groups:
        group_lines = []
        for g in groups:
            role = _group_role(g)
            pids = _group_product_ids(g)
            group_lines.append(f"- {role}: {len(pids)} 件" + (f" ({', '.join(pids[:3])})" if pids else "（缺失）"))
        lines.append("[当前检索分组]\n" + "\n".join(group_lines))

    if state.retrieved_products:
        cand_lines = [
            f"- {p.get('product_id')}: {p.get('brand', '')} {str(p.get('title', ''))[:40]} ¥{p.get('price', 0)}"
            for p in state.retrieved_products[:6]
        ]
        lines.append("[已有候选商品]\n" + "\n".join(cand_lines))

    runtime_ctx = runtime_context_summary(state)
    if runtime_ctx:
        lines.append(runtime_ctx)
    return "\n\n".join(lines)


async def _node_adaptive_refine(state: WorkflowState) -> WorkflowState:
    """受控自适应补充循环（最多 MAX_ADAPTIVE_REFINE_ROUNDS 轮）。

    仅在 sufficiency_gate 检测到明确缺口时触发：
    - 强制只读（allow_tool_writes=False）
    - 不重跑 Router / QU，不额外调 _make_plan
    - 复用 ToolPolicy + ToolRuntime 执行预算、去重、隔离归并
    - 缺口清空、模型不再调工具或签名重复时立刻停止
    """
    from app.model_gateway.gateway import get_model_gateway

    t0 = time.perf_counter()
    state.allow_tool_writes = False
    ToolPolicy.enter_adaptive_refine(state)

    schemas = _refine_tool_schemas()
    if not schemas:
        return state

    gaps = list(state.adaptive_gaps or [])
    state.messages = [{"role": "user", "content": _build_refine_prompt(state, gaps)}]
    state.adaptive_refined = True
    rounds_run = 0
    before_count = len(state.retrieved_products or [])

    for round_idx in range(1, MAX_ADAPTIVE_REFINE_ROUNDS + 1):
        rounds_run = round_idx
        state.round_no += 1
        t_llm = time.perf_counter()
        try:
            choice = await get_model_gateway().chat_with_tools(
                "tool_calling",
                state.messages,
                schemas,
                system=_REFINE_SYSTEM,
            )
        except Exception as exc:  # noqa: BLE001 — 补查模型故障不破坏首步已有结果
            logger.warning("adaptive_refine llm failed at round %d: %s", round_idx, exc)
            trace(state, "adaptive_refine", f"round={round_idx} degraded: {type(exc).__name__}", status="fallback")
            break

        calls = (choice or {}).get("tool_calls") or []
        content = (choice or {}).get("content") or ""
        llm_ms = round((time.perf_counter() - t_llm) * 1000)

        if not calls:
            trace(state, "adaptive_refine", f"round={round_idx} converged without tools", latency_ms=llm_ms)
            break

        sig = call_signature(calls)
        if sig in state.call_signatures:
            trace(state, "adaptive_refine", f"round={round_idx} repeated signature -> stop", latency_ms=llm_ms)
            break
        state.call_signatures.append(sig)

        backfill_assistant_message(state, calls, content)
        await ToolRuntime.execute_batch(state, calls)

        # 若本轮补搜带来了新商品，同步补齐检索组记录，供后续缺口重评与简报使用
        remaining_gaps = evaluate_sufficiency_gaps(state)
        state.adaptive_gaps = remaining_gaps
        if not remaining_gaps or state.transition == "finalize":
            trace(
                state,
                "adaptive_refine",
                f"round={round_idx} resolved gaps (products {before_count}->{len(state.retrieved_products or [])})",
                latency_ms=llm_ms,
            )
            break

    state.adaptive_refine_rounds = rounds_run
    state.transition = "finalize"
    state.timing["adaptive_refine_ms"] = round((time.perf_counter() - t0) * 1000)
    return state


async def _node_post_refine_check(state: WorkflowState) -> WorkflowState:
    """补查结束后刷新精排（仅非 V9）与证据充足性报告。"""
    if state.retrieved_products:
        state = await _node_reranker(state)
    return _node_evidence_check(state)


def build_adaptive_workflow(*, include_response: bool = False) -> StateGraph:
    """构建统一自适应受控 Agent 图（唯一导购主图，参数化控制是否含 response/guard）。"""
    wf = StateGraph(WorkflowState)
    wf.add_node("visual", _traced("visual", _node_visual))
    wf.add_node("router", _traced("router", _node_router))
    wf.add_node("seed_execute", _traced("seed_execute", _node_seed_execute))
    wf.add_node("reranker", _traced("reranker", _node_reranker))
    wf.add_node("evidence_check", _traced("evidence_check", _node_evidence_check))
    wf.add_node("sufficiency_gate", _traced("sufficiency_gate", _node_sufficiency_gate))
    wf.add_node("adaptive_refine", _traced("adaptive_refine", _node_adaptive_refine))
    wf.add_node("post_refine_check", _traced("post_refine_check", _node_post_refine_check))
    wf.add_node("decision", _traced("decision", _node_decision))

    deliver_target = "response" if include_response else END
    if include_response:
        wf.add_node("response", _traced("response", _node_response))
        wf.add_node("guard", _traced("guard", _node_guard))

    wf.set_entry_point("visual")
    wf.add_edge("visual", "router")
    wf.add_conditional_edges(
        "router",
        _route_after_router,
        {"deliver": deliver_target, "seed_execute": "seed_execute"},
    )
    wf.add_edge("seed_execute", "reranker")
    wf.add_edge("reranker", "evidence_check")
    wf.add_edge("evidence_check", "sufficiency_gate")
    wf.add_conditional_edges(
        "sufficiency_gate",
        _route_after_gate,
        {"adaptive_refine": "adaptive_refine", "decision": "decision"},
    )
    wf.add_edge("adaptive_refine", "post_refine_check")
    wf.add_edge("post_refine_check", "decision")

    if include_response:
        wf.add_edge("decision", "response")
        wf.add_edge("response", "guard")
        wf.add_edge("guard", END)
    else:
        wf.add_edge("decision", END)
    return wf


_compiled_adaptive: dict[bool, Any] = {}


def get_adaptive_workflow(*, include_response: bool = False):
    """获取已编译的统一自适应图（进程内缓存）。"""
    if include_response not in _compiled_adaptive:
        _compiled_adaptive[include_response] = build_adaptive_workflow(include_response=include_response).compile()
    return _compiled_adaptive[include_response]


async def run_adaptive_workflow(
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
) -> WorkflowState:
    """运行统一自适应受控 Agent 图（支持缓存、黑板追踪、流式/非流式同源）。"""
    _ = enable_checkpoint  # 保留与旧 run_workflow 签名兼容
    resolved_mode = mode or ("lite" if fast_mode else "standard")
    include_response = not no_response
    wf = get_adaptive_workflow(include_response=include_response)
    ensure_trace_id(session_id)

    async def _run_once() -> WorkflowState:
        if prefill_state is not None:
            state = prefill_state
            state.session_id = session_id or state.session_id
            state.user_id = user_id or state.user_id
            state.conversation_id = conversation_id or state.conversation_id
            state.user_query = user_query
            state.image_url = image_url
            state.context_prompt = context_prompt
            state.mode = resolved_mode
            state.allow_tool_writes = False
        else:
            state = WorkflowState(
                session_id=session_id or "",
                user_id=user_id,
                conversation_id=conversation_id,
                user_query=user_query,
                image_url=image_url,
                context_prompt=context_prompt,
                mode=resolved_mode,
                allow_tool_writes=False,
            )

        bb_token = set_current_board(Blackboard())
        try:
            raw = await wf.ainvoke(state)
        finally:
            reset_current_board(bb_token)
        return WorkflowState(**raw) if isinstance(raw, dict) else raw

    # 缓存键包含短期上下文指纹（pending_question / 最近一轮问答），防止不同语境下同句“要/好/便宜点”串缓存
    from app.services.session_turn_buffer import get_session_turn_buffer

    buf_snap = get_session_turn_buffer().get_snapshot(session_id, user_id=user_id, conversation_id=conversation_id)
    ctx_fingerprint = f"{buf_snap.get('pending_question') or ''}|{buf_snap.get('last_query') or ''}"[:120]
    cache_key = make_key(
        "adaptive_workflow",
        user_query,
        image_url or "noimg",
        user_id or "guest",
        conversation_id or "noconv",
        resolved_mode,
        "nr" if no_response else "full",
        ctx_fingerprint,
        (context_prompt or "")[:120],
    )
    if not use_cache:
        state = await _run_once()
    else:
        state = await cached(
            cache_key,
            REDIS_CACHE_TTL_WORKFLOW,
            _run_once,
            serializer=lambda v: json.dumps(v.model_dump(), ensure_ascii=False, default=str),
            deserializer=lambda s: WorkflowState(**json.loads(s)),
        )
        if isinstance(state, dict):
            state = WorkflowState(**state)

    if include_response:
        from app.verification.response_delivery import finalize_response

        finalize_response(state, state.answer or "", _guard)
    return state

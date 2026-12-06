"""V1 Router Agent — 意图识别、约束抽取、检索计划生成。

使用 Qwen LLM (intent_understanding capability) 从自然语言中抽取结构化购物需求。
"""

import json
import logging
import re

from app.agents.base import BaseAgent
from app.model_gateway.gateway import get_model_gateway
from app.prompts.agent_prompts import build_router_prompt
from app.schemas.a2a import AgentCard
from app.schemas.workflow import Constraints, RetrievalPlan, SubQuery, WorkflowState
from app.services.session_turn_buffer import extract_pending_question, get_session_turn_buffer
from app.services.shopping_intent import is_cart_add_request

logger = logging.getLogger(__name__)

VALID_CATEGORIES = {"数码电子", "美妆护肤", "服饰运动", "食品饮料",
                    "家居用品", "母婴用品", "运动户外", "个护清洁"}

_AFFIRMATIVE_REPLIES = frozenset({
    "要", "好", "行", "可以", "对", "是的", "嗯", "买", "要的", "好的", "行的", "对啊",
    "是", "要买", "想看", "想买", "想看下", "看看", "看看吧", "试试", "来一个", "整一个",
    "搞一个", "来点", "推几个", "推荐一下", "好呀", "好啊", "可以呀", "嗯嗯",
})


def _extract_search_phrase_from_question(pending_q: str) -> str:
    """从欧米上一轮引导问句中剥离口语前缀，抽出核心商品检索词。

    例如：「要不要我帮你看看方便速食或者解馋小零食？」→ 「方便速食 零食」
    """
    text = (pending_q or "").strip()
    if not text:
        return ""
    # 剥离问句尾标点与常见引导前缀
    text = re.sub(r"[？?！!。~～]+$", "", text).strip()
    text = re.sub(
        r"^(?:那|那么|不过|另外)?(?:要不要|需要|想不想|想要|想看|可以|是否)?(?:我|欧米)?(?:来)?(?:帮你|给你|为你|一起)?"
        r"(?:看看|找找|挑挑|挑点|选选|推荐点|推荐几款|推荐一下|推荐|逛逛|看点|来点|买点)?",
        "",
        text,
    ).strip()
    text = re.sub(r"(?:或者|还是|以及|和|或|、|，|,)+", " ", text)
    text = re.sub(r"(?:呢|呀|吗|吧|哦|哟|喵)$", "", text).strip()
    text = re.sub(r"\s+", " ", text).strip()
    return text[:40]


def _parse_qu_json(raw: str) -> dict:
    """解析 QU LLM 的 JSON 输出（兼容 markdown 围栏）。"""
    raw = (raw or "").strip()
    if "```" in raw:
        block = raw.split("```")[1]
        if block.startswith("json"):
            block = block[4:]
        raw = block.strip()
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, IndexError):
        return {}


async def aunderstand_query(query: str, context: str = "") -> dict:
    """QU V2 结构化理解（意图+约束+sub_queries 拆分）—— Router 与 OmniAgent 共用。

    缓存 key 维持 query 粒度（双链路同 query 零成本共享）；失败返回 {} 由调用方降级。
    """
    from app.core.cache import cached, make_key
    from app.core.config import REDIS_CACHE_TTL_REWRITE

    # 追问必须看本轮上下文；只按 query 缓存会让“便宜点/换一个”错误复用别的会话计划。
    cache_key = make_key("router_intent", "v9", query, context[-1200:])

    async def _do():
        gateway = get_model_gateway()
        prompt = build_router_prompt(context, query)
        raw = await gateway.chat("intent_understanding", prompt)
        parsed = _parse_qu_json(raw)
        if not parsed:
            logger.warning(f"QU LLM returned unparseable response: {raw[:200]}")
        return parsed or {}

    return await cached(cache_key, REDIS_CACHE_TTL_REWRITE, _do)


def validate_sub_queries(raw_sq) -> list[SubQuery]:
    """sub_queries 合并校验：非 list 丢弃；query 空跳过；坏 category 置 None；
    最多 5 条；仅 1 条视为不拆（清空）。校验失败降级 = 现状单查询行为。"""
    if not isinstance(raw_sq, list):
        return []
    out: list[SubQuery] = []
    for item in raw_sq[:5]:
        if not isinstance(item, dict) or not str(item.get("query") or "").strip():
            continue
        cat = item.get("category")
        if cat not in VALID_CATEGORIES:
            cat = None
        try:
            bh = float(item["budget_hint"]) if item.get("budget_hint") is not None else None
        except (TypeError, ValueError):
            bh = None
        out.append(SubQuery(role=str(item.get("role") or "")[:20],
                            query=str(item["query"]).strip()[:40],
                            category=cat, budget_hint=bh,
                            entity_terms=[str(x)[:40] for x in (item.get("entity_terms") or [])[:8]],
                            must_constraints=[str(x)[:60] for x in (item.get("must_constraints") or [])[:8]],
                            soft_preferences=[str(x)[:60] for x in (item.get("soft_preferences") or [])[:8]],
                            avoid_constraints=[str(x)[:60] for x in (item.get("avoid_constraints") or [])[:8]],
                            evidence_focus=[str(x)[:30] for x in (item.get("evidence_focus") or [])[:5]],
                            answer_goal=str(item.get("answer_goal") or "")[:100],
                            ambiguity=str(item.get("ambiguity") or "")[:120]))
    return out if len(out) >= 2 else []


class RouterAgent(BaseAgent):

    def _build_card(self) -> AgentCard:
        return AgentCard(
            agent_id="router",
            name="Router Agent",
            description="意图识别 & 约束抽取 & 检索计划生成",
            capabilities=["intent_recognition", "constraint_extraction", "retrieval_planning"],
            input_schema={"user_query": "string"},
            output_schema={"intent": "string", "constraints": "object", "retrieval_plan": "object"},
        )

    async def execute(self, state: WorkflowState) -> WorkflowState:
        action = "intent_and_constraints"
        self._start_trace(state, action, state.user_query[:120])

        # 快速路径: 如果约束已由引导流程预填 (category + sub_category)，跳过 LLM
        c = state.constraints
        has_prefilled = bool(c.category and c.sub_category)

        # 规则解析作为可靠基础
        raw_query = (state.user_query or "").strip()
        rule_result = _rule_based_parse(raw_query)

        # 异步构建会话上下文（登录用户走 PG 异步投影，游客走进程内短期 SessionTurnBuffer）
        context, snapshot = await self._abuild_session_context(state)
        pending_q = str(snapshot.get("pending_question") or "").strip()
        if not pending_q and snapshot.get("last_answer"):
            pending_q = extract_pending_question(str(snapshot.get("last_answer") or "")) or ""

        # 欧米问了问题，用户回复简短肯定词 → 从 pending_question 抽出检索短语，
        # 不篡改 state.user_query 原话，而是写入 rewritten_query 作为精准检索词。
        pending_phrase = ""
        is_affirmative = raw_query.rstrip("！!。.~～呀啊吧") in _AFFIRMATIVE_REPLIES
        if is_affirmative:
            if pending_q:
                pending_phrase = _extract_search_phrase_from_question(pending_q)
                if pending_phrase:
                    rule_result = _rule_based_parse(pending_phrase)
                    rule_result["intent"] = "recommend"
                    rule_result["rewritten_query"] = pending_phrase
            elif not has_prefilled and not state.image_url and not snapshot.get("last_products") and not (snapshot.get("constraints") or {}).get("category"):
                # 既没有上轮引导问句，也没有历史商品/品类上下文 → 孤立单字肯定词直接暖心澄清，不瞎搜报错
                state.intent = "recommend"
                state.needs_clarification = True
                state.clarification_question = (
                    "想看哪一类好物呀？零食速食、数码耳机、美妆护肤或日用家居我都能帮你挑，告诉我品类或预算就行～"
                )
                state.clarification_options = []
                return self._finish_trace(state, "[clarify] standalone affirmative without context")

        # lite 档或预填约束：跳过 LLM，只用规则（P2-1：state.mode 替代 [FAST_MODE] 字符串）
        fast_mode = state.mode == "lite"
        llm_result = {}
        if not has_prefilled and not fast_mode:
            try:
                llm_query = pending_phrase if (pending_phrase and not context) else state.user_query
                llm_result = await aunderstand_query(llm_query, context)
            except Exception as e:
                logger.warning(f"Router LLM failed, falling back to rules: {e}")

        # 合并：LLM 增强规则，但高置信度规则意图不被 LLM 覆盖
        llm_filtered = {k: v for k, v in llm_result.items() if v}
        merged = {**rule_result, **llm_filtered}

        # 品类安全校验: LLM 返回的 category 必须在已知品类中, 否则回退到规则结果
        # 过滤 LLM 返回的字符串 "null" / "none" / "" 等无效值
        llm_filtered = {k: v for k, v in llm_filtered.items()
                        if v and str(v).lower() not in ("null", "none", "")}
        llm_cat = llm_filtered.get("category")
        if llm_cat and llm_cat not in VALID_CATEGORIES:
            logger.warning(f"Router LLM returned invalid category '{llm_cat}', falling back to rule: {rule_result.get('category')}")
            merged["category"] = rule_result.get("category")  # None is fine — no category filter

        # 规则强检测的意图不被 LLM 覆盖 (词库匹配比 LLM 语义判断更可靠)
        # compare 同属词库强检测（"对比/比较/vs"）：不保护会被 LLM 降级为 recommend，
        # 导致动态编排的 compare_retrieval 多目标检索永远不触发（灰度手测实锤）
        # QU V2: bundle/replenish 同为强词表（"搭一套/再来一"）；gift/knowledge 词易误判，允许 LLM 纠正
        HIGH_CONFIDENCE_INTENTS = {"chitchat", "risk_check", "shop_action", "compare",
                                   "bundle", "replenish"}
        # 若用户在回答上一轮引导问句，不允许被误判为 chitchat
        if pending_phrase and merged.get("intent") == "chitchat":
            merged["intent"] = "recommend"
        # 规则强检测的意图不被 LLM 覆盖
        if rule_result.get("intent") in HIGH_CONFIDENCE_INTENTS:
            merged["intent"] = rule_result["intent"]
            if rule_result["intent"] == "chitchat":
                merged["category"] = None
                merged["sub_category"] = None
                merged["budget_max"] = None
                merged["retrieval_channels"] = []
        # LLM 不能把明确的购物意图降级为闲聊 — 但仅当规则解析有明确购物信号时才拦截
        # (规则默认 intent="recommend"，无信号时 LLM 的 chitchat 判断应生效)
        if rule_result.get("intent") == "recommend" and merged.get("intent") == "chitchat":
            rule_has_signal = bool(
                rule_result.get("category")
                or rule_result.get("budget_max")
                or rule_result.get("rewritten_query")
                or (rule_result.get("spec_keywords") and len(rule_result.get("spec_keywords", [])) >= 2)
                or rule_result.get("must_have")
                or state.image_url  # 有图片→用户想搜商品，不是闲聊
            )
            if rule_has_signal:
                merged["intent"] = "recommend"
            # 否则保持 LLM 的 chitchat 判断

        # 如果引导流程预填了约束，直接沿用，不被规则/LLM覆盖
        if has_prefilled:
            merged["category"] = c.category
            merged["sub_category"] = c.sub_category
            if c.budget_max is not None:
                merged["budget_max"] = c.budget_max
            if c.budget_min is not None:
                merged["budget_min"] = c.budget_min
        # Profile 偏好中的避雷标签始终合并（不被 LLM 覆盖）
        prefill_avoid = getattr(c, "exclude_tags", None) or []
        if prefill_avoid:
            merged["avoid"] = list(set((merged.get("avoid") or []) + prefill_avoid))

        state.intent = merged.get("intent", "recommend")
        # QU V2: gift_profile 仅 gift 意图透传（dict 且非空）
        gift_profile = merged.get("gift_profile")
        if state.intent != "gift" or not isinstance(gift_profile, dict) or not gift_profile:
            gift_profile = None
        state.constraints = Constraints(
            category=merged.get("category"),
            sub_category=merged.get("sub_category"),
            budget_max=merged.get("budget_max"),
            budget_min=merged.get("budget_min"),
            scenario=merged.get("scenario"),
            scenario_keywords=merged.get("scenario_keywords") or [],
            spec_keywords=merged.get("spec_keywords") or [],
            must_tags=merged.get("must_have") or [],
            exclude_tags=merged.get("avoid") or [],
            gift_profile=gift_profile,
        )
        if gift_profile:
            # 送礼视角注入 Response（prompt 规则：上下文含[送礼场景]时以送礼视角组织）
            state.context_prompt = (state.context_prompt or "") + (
                f"\n[送礼场景] 对象:{gift_profile.get('recipient', '未知')} "
                f"场合:{gift_profile.get('occasion', '未知')}")

        channels = merged.get("retrieval_channels", ["text", "review"])
        if state.intent == "chitchat":
            channels = []  # 闲聊不需要检索
        else:
            if "text" not in channels:
                channels.insert(0, "text")
            if "review" not in channels:
                channels.append("review")
        if merged.get("need_policy_check"):
            if "policy" not in channels:
                channels.append("policy")

        rewritten = str(merged.get("rewritten_query") or "").strip()
        if rewritten.lower() in ("null", "none") or rewritten.rstrip("！!。.~～") in _AFFIRMATIVE_REPLIES:
            rewritten = ""
        if not rewritten:
            rewritten = pending_phrase or str(rule_result.get("rewritten_query") or "").strip()

        state.retrieval_plan = RetrievalPlan(
            channels=channels,
            category=merged.get("category"),
            sub_category=merged.get("sub_category"),
            top_k=10 if merged.get("intent") == "compare" else (8 if merged.get("avoid") else 5),
            priority="coverage" if merged.get("intent") == "compare" else "balanced",
            sub_queries=validate_sub_queries(merged.get("sub_queries")),
            rewritten_query=rewritten[:80],
            entity_terms=[str(x)[:40] for x in (merged.get("entity_terms") or [])[:8]],
            must_constraints=[str(x)[:60] for x in (merged.get("must_constraints") or merged.get("must_have") or [])[:8]],
            soft_preferences=[str(x)[:60] for x in (merged.get("soft_preferences") or [])[:8]],
            avoid_constraints=[str(x)[:60] for x in (merged.get("avoid_constraints") or merged.get("avoid") or [])[:8]],
            evidence_focus=[str(x)[:30] for x in (merged.get("evidence_focus") or [])[:5]],
            answer_goal=str(merged.get("answer_goal") or "")[:100],
            ambiguity=str(merged.get("ambiguity") or "")[:120],
        )

        llm_used = "rule+llm" if llm_result else "rule_only"
        summary = (
            f"[{llm_used}] intent={state.intent}, cat={state.constraints.category}, "
            f"rewritten={state.retrieval_plan.rewritten_query or '-'}, "
            f"budget={state.constraints.budget_max}, channels={channels}"
        )
        return self._finish_trace(state, summary)

    def _parse_llm(self, raw: str) -> dict:
        """解析 LLM JSON 输出"""
        raw = raw.strip()
        if "```" in raw:
            block = raw.split("```")[1]
            if block.startswith("json"):
                block = block[4:]
            raw = block.strip()
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, IndexError):
            return {}

    async def _abuild_session_context(self, state: WorkflowState) -> tuple[str, dict]:
        """异步构建 Router 会话上下文：登录用户走 PG 异步投影，游客走短期 SessionTurnBuffer。"""
        visual = state.visual_result if isinstance(state.visual_result, dict) else {}
        visual_parts: list[str] = []
        if visual and float(visual.get("confidence") or 0) >= 0.35:
            details = [
                f"{label}:{visual.get(key)}"
                for key, label in (("brand", "品牌"), ("product_name", "名称"), ("model", "型号"),
                                   ("specs", "规格"), ("category", "目录大类"), ("sub_category", "细类"))
                if visual.get(key)
            ]
            if details:
                visual_parts.append("图片识别到的商品线索（仅作辅助，不要当作用户原话）：" + "；".join(details))

        if state.chat_context is not None:
            snapshot = {**state.chat_context["snapshot"], "messages": state.chat_context["recent"]}
            return self._format_snapshot_context(state, snapshot, visual_parts), snapshot
        snapshot: dict = {}
        if state.conversation_id and state.user_id:
            try:
                from app.services.conversation_service import get_conversation_service

                svc = get_conversation_service()
                snapshot = (await svc.aget_context_projection(state.conversation_id, user_id=state.user_id)) or {}
            except Exception:
                snapshot = {}

        # 游客或 PG 投影尚未包含短期问答时，融合进程内短期会话缓冲（绝不落库）
        buf_snap = get_session_turn_buffer().get_snapshot(
            state.session_id, user_id=state.user_id, conversation_id=state.conversation_id,
        )
        if buf_snap:
            if not snapshot:
                snapshot = buf_snap
            else:
                for key in ("pending_question", "last_answer", "last_query", "last_intent", "recent_turns", "messages"):
                    if not snapshot.get(key) and buf_snap.get(key):
                        snapshot[key] = buf_snap[key]

        # 同步近期完整消息进 state.recent_turns，供下游闲聊/推荐模型共享记忆
        if not state.recent_turns:
            if isinstance(snapshot.get("messages"), list) and snapshot["messages"]:
                state.recent_turns = list(snapshot["messages"])[-6:]
            elif isinstance(snapshot.get("recent_turns"), list) and snapshot["recent_turns"]:
                turns: list[dict] = []
                for item in snapshot["recent_turns"][-3:]:
                    if item.get("user_query"):
                        turns.append({"role": "user", "content": str(item["user_query"])})
                    if item.get("assistant_answer"):
                        turns.append({"role": "assistant", "content": str(item["assistant_answer"])})
                state.recent_turns = turns

        if not snapshot:
            return (("## 图片线索\n- " + "\n- ".join(visual_parts) + "\n") if visual_parts else ""), {}

        return self._format_snapshot_context(state, snapshot, visual_parts), snapshot

    def _build_session_context(self, state: WorkflowState) -> str:
        """同步兼容包装（保留给旧单测直接调用）。"""
        visual = state.visual_result if isinstance(state.visual_result, dict) else {}
        visual_parts: list[str] = []
        if visual and float(visual.get("confidence") or 0) >= 0.35:
            details = [
                f"{label}:{visual.get(key)}"
                for key, label in (("brand", "品牌"), ("product_name", "名称"), ("model", "型号"),
                                   ("specs", "规格"), ("category", "目录大类"), ("sub_category", "细类"))
                if visual.get(key)
            ]
            if details:
                visual_parts.append("图片识别到的商品线索（仅作辅助，不要当作用户原话）：" + "；".join(details))
        snapshot: dict = {}
        if state.conversation_id:
            try:
                from app.services.conversation_service import get_conversation_service

                snapshot = get_conversation_service().get_context_snapshot_sync(
                    state.conversation_id, user_id=state.user_id
                ) or {}
            except Exception:
                snapshot = {}
        if not snapshot and state.session_id:
            snapshot = get_session_turn_buffer().get_snapshot(
                state.session_id, user_id=state.user_id, conversation_id=state.conversation_id,
            )
        if not snapshot:
            return ("## 图片线索\n- " + "\n- ".join(visual_parts) + "\n") if visual_parts else ""
        return self._format_snapshot_context(state, snapshot, visual_parts)

    @staticmethod
    def _format_snapshot_context(state: WorkflowState, snapshot: dict, visual_parts: list[str]) -> str:
        try:
            parts = []
            acc = snapshot.get("constraints", {})
            last_q = snapshot.get("last_query", "")
            last_intent = snapshot.get("last_intent", "")
            last_answer = snapshot.get("last_answer", "")
            pending_q = snapshot.get("pending_question", "")
            products = snapshot.get("last_products", [])

            # 欧米待答问题 (最高优先级 — 帮助 LLM 理解用户可能在回答什么)
            if pending_q and pending_q != last_q:
                parts.append(f"⚠️ 欧米上一轮问了用户一个问题: 「{pending_q}」")
                parts.append("→ 用户当前回复很可能是在回答这个问题。请从问题内容推断意图和品类，并在 rewritten_query 输出要检索的具体商品词，忽略下方旧话题约束。")

            if last_q and last_q != state.user_query:
                parts.append(f"上一轮用户说了: 「{last_q}」")
            if last_answer:
                answer_short = last_answer[-200:] if len(last_answer) > 200 else last_answer
                parts.append(f"上一轮欧米回复: 「{answer_short}」")
            if last_intent:
                parts.append(f"上一轮意图: {last_intent}")
            if acc.get("category"):
                parts.append(f"当前话题品类: {acc['category']}")
            if acc.get("sub_category"):
                # 仅当当前 query 仍包含子品类关键词时才继承，防止话题已切换但子品类锁死
                from app.decision.rules import detect_sub_category
                cur_sub = detect_sub_category(state.user_query, acc.get("category"))
                if cur_sub:
                    parts.append(f"当前话题子品类: {cur_sub}")
                # 否则不注入旧子品类，让 LLM 自由判断
            if acc.get("budget_max") is not None:
                parts.append(f"当前预算上限: ¥{acc['budget_max']}")
            if acc.get("scenario"):
                parts.append(f"当前场景: {acc['scenario']}")

            # 结构化商品摘要 (供指代解析)
            if products:
                product_summary = "、".join(
                    f"#{i+1} {p.get('brand','')} {p.get('title','')[:30]}"
                    if isinstance(p, dict)
                    else f"#{i+1} {p}"
                    for i, p in enumerate(products[:3])
                )
                parts.append(f"上一轮推荐商品: {product_summary}")

            # 最近多轮摘要
            recent = snapshot.get("recent_turns", [])
            if isinstance(recent, list) and recent:
                prev_turns = recent[-2:]
                parts.append(f"最近{len(prev_turns)}轮对话摘要:")
                for i, t in enumerate(prev_turns):
                    uq = t.get("user_query", "")[:80]
                    aa = t.get("assistant_answer", "")[:80]
                    parts.append(f"  第{i+1}轮 — 用户: 「{uq}」→ 欧米: 「{aa}」")

            parts.extend(visual_parts)
            if parts:
                return "## 对话上下文\n" + "\n".join(f"- {p}" for p in parts) + "\n"
            return ""
        except Exception:
            return ""


def _rule_based_parse(query: str) -> dict:
    """规则兜底 — 不依赖 LLM 的约束解析。

    注意: 此函数无法访问上下文，对于单字肯定回复("要""好"等)无法推断意图。
    但返回 intent="recommend" 而不是 "chitchat"，让 LLM (非Mock模式) 或
    MockChat 智能推断覆盖。当 LLM 不可用时，短文本默认走推荐流程。
    """
    import re
    q = query.lower()
    result = {
        "intent": "recommend",
        "category": None,
        "sub_category": None,
        "budget_max": None,
        "budget_min": None,
        "scenario": None,
        "scenario_keywords": [],
        "spec_keywords": [],
        "must_have": [],
        "avoid": [],
        "need_visual": False,
        "need_policy_check": False,
        "need_compatibility_check": False,
        "retrieval_channels": ["text", "review"],
    }

    # 欧米问了用户一个问题，用户回答"要/好/行" → 从问题中提取搜索意图
    # 在 _build_session_context 中已传递 pending_question，此处做规则兜底
    # (实际替换逻辑在 execute() 中根据上下文完成)

    # 词库快速拦截: 命中→直接chitchat省LLM调用, 未命中→LLM Router判断
    chitchat_patterns = [
        # 纯礼貌
        "你好", "嗨", "哈喽", "hello", "hi", "在吗", "早", "早上好", "下午好", "晚上好",
        "谢谢", "感谢", "多谢", "拜拜", "再见", "晚安", "回头见",
        # 问身份/能力
        "你是谁", "你叫什么", "你的名字", "你是什么", "介绍一下自己",
        "你能做什么", "你会什么", "你有什么功能", "你能干嘛", "你能干什么",
        "你是AI", "你是机器人", "你是人工",
        # AI/助手相关闲聊
        "豆包", "欧米", "豆包和", "你和豆包", "豆包是谁", "claude", "gpt", "chatgpt",
        "你是哪个模型", "模型", "大模型", "基于什么",
        # 日常情感（注意：饥饿/口渴/想吃/想喝属于食品饮料消费信号，不再硬锁为 chitchat）
        "想你", "爱你", "喜欢你", "摸摸", "抱抱", "贴贴",
        "好累", "好困", "好无聊", "好烦", "好难过", "好开心",
        "无聊", "累了", "困了", "烦死了", "郁闷", "崩溃",
        "天气", "心情", "开心", "难过", "烦", "郁闷",
        "聊天", "笑话", "讲笑话", "唱歌", "故事", "讲故事", "背诗",
        # 测试/开发相关
        "测试", "test", "你能收到", "听到吗", "在不在",
        # 单字闲聊 (不要误判为商品搜索)
        "哈哈", "呵呵", "嘿嘿", "哦", "嗯", "啊", "哎",
        # emoji/符号类
        "？", "？？", "？？？", "。。。", "...", "。", ".", "!", "！",
    ]
    # "喜欢XX品牌"可能被个别模式(如"苹果")误判 → 含品牌/品类词的跳过
    chitchat_hit = any(w in q for w in chitchat_patterns)
    if chitchat_hit:
        has_product_context = any(w in q for w in ["喜欢", "想要", "买", "推荐", "品牌", "降噪",
            "耳机", "手机", "衣服", "鞋", "精华", "面霜", "数码", "护肤", "充电", "健身"])
        if not has_product_context:
            result["intent"] = "chitchat"
        result["category"] = None
        result["retrieval_channels"] = []
        return result

    # Intent
    # 购物车操作 (最高优先级，避免被其他意图误判)
    if is_cart_add_request(q) or any(w in q for w in ["下单", "结算", "结账",
                              "删掉第", "删除第", "去掉第", "移除第", "清空购物车",
                              "地址用默认", "默认地址"]):
        result["intent"] = "shop_action"
        result["retrieval_channels"] = []
    elif any(w in q for w in ["搭一套", "搭配一套", "成套", "一整套", "配齐", "搭配一身"]):
        result["intent"] = "bundle"
    elif any(w in q for w in ["再来一", "回购", "补货"]) or ("上次买" in q and "再" in q):
        result["intent"] = "replenish"
    elif any(w in q for w in ["对比", "比较", "vs", "哪个好", "选哪个"]):
        result["intent"] = "compare"
    elif any(w in q for w in ["风险", "副作用", "安全", "过敏", "发热", "爆炸"]):
        result["intent"] = "risk_check"
        result["retrieval_channels"] = ["text", "review"]
    elif any(w in q for w in ["兼容", "适配", "支持", "能不能用", "能不能配"]):
        result["intent"] = "compatibility_check"
        result["need_compatibility_check"] = True
    elif any(w in q for w in ["替代", "代替", "换一个", "其他", "别的", "类似"]):
        result["intent"] = "alternative"
    elif ("送" in q and any(w in q for w in ["礼物", "生日礼", "情人节", "母亲节", "父亲节"])) \
            or any(w in q for w in ["送女朋友", "送男朋友", "送爸妈", "送妈妈", "送爸爸"]):
        # gift 词易误判（"送货"等），仅作规则默认，不进高置信，允许 LLM 纠正
        result["intent"] = "gift"
    elif any(w in q for w in ["什么区别", "有啥区别", "怎么选", "什么是", "科普一下"]):
        # knowledge 同理仅规则默认
        result["intent"] = "knowledge"

    # Category / Budget / Scenario — 统一使用共享规则模块
    from app.decision.rules import detect_category, detect_budget, detect_scenario, detect_sub_category

    result["category"] = detect_category(query)
    result["sub_category"] = detect_sub_category(query, result["category"])
    result["budget_max"] = detect_budget(query)
    result["scenario"] = detect_scenario(query)

    # 消费状态隐式表达（如「我好饿」「好渴」「想喝点什么」）→ 直接识别食品饮料需求与改写词
    if not result["category"]:
        if any(w in q for w in ("好饿", "饿了", "想吃", "嘴馋", "夜宵", "垫垫肚子")):
            result["category"] = "食品饮料"
            result["rewritten_query"] = "方便速食 零食"
        elif any(w in q for w in ("好渴", "口渴", "想喝", "喝奶茶", "喝咖啡", "喝点")):
            result["category"] = "食品饮料"
            result["rewritten_query"] = "饮料 咖啡 茶饮"

    # 排除关键词: 严格匹配 "不要XX"/"不想买XX"/"排除XX"
    # 常见的非品牌噪音词 — 被正则抓到但不应作为避雷标签
    _NOISE_TAGS = {"东西", "商品", "这些", "那些", "这个", "那个", "什么", "一点",
                   "贵的", "便宜的", "太贵", "太便宜", "国产", "进口", "的"}
    exclude_patterns = [
        r'不要\s*([^\s，。,]+)',      # "不要小米" "不要含酒精的"
        r'不想[买要]\s*([^\s，。,]+)', # "不想买索尼"
        r'排除\s*([^\s，。,]+)',      # "排除华为"
        r'除了\s*([^\s，。，]+)(?:以外|之外|不要[买要]?)',  # "除了兰蔻以外/不要" (排除)
    ]
    for pat in exclude_patterns:
        for m in re.finditer(pat, q):
            tag = m.group(1).strip().rstrip('，。、的')
            # 严格门槛: ≥2字符 且 不是无意义噪音词
            if tag and len(tag) >= 2 and tag not in _NOISE_TAGS and tag not in result["avoid"]:
                result["avoid"].append(tag)

    # 展开品牌中英文别名 (用户说"不要Nike" → 同时排除 "Nike" 和 "耐克")
    from app.decision.rules import expand_brand_aliases
    result["avoid"] = expand_brand_aliases(result["avoid"])

    return result

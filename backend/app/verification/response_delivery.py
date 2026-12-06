"""Select one checked answer for transport and conversation history."""

import logging
import re
from decimal import Decimal

from app.services.recommendation_brief import build_recommendation_brief
from app.verification.response_prices import format_amount, resolve_price_refs

logger = logging.getLogger(__name__)


def check_response(state, candidate: str, guard, cards: list[dict]) -> dict:
    products = state.retrieved_products or []
    card_ids = [product.get("product_id") for product in cards]
    guard_state = state.model_copy(update={
        "answer": candidate.strip(),
        "retrieved_products": cards + [item for item in products if item.get("product_id") not in card_ids],
        "answer_cited_pids": card_ids,
    })
    try:
        guard.check(guard_state)
        return dict(guard_state.harness_report or {})
    except Exception:
        logger.exception("Answer verification failed")
        return {"passed": False, "failure_source": "response_guard"}


def repair_price_text(state, candidate: str, guard, cards: list[dict], report: dict) -> tuple[str, dict]:
    """Edit only the reported amount, and check the revised answer once."""
    if report.get("price_accurate") is not False:
        return candidate, report
    issues = [item for item in report.get("guard_issues", []) if item.get("check") == "price"]
    if set(report.get("failure_reasons") or []) - {issue["reason"] for issue in issues}:
        return candidate, report
    optional = not re.search(r"多少钱|什么价|价格|售价|报价|贵多少|便宜多少|差价", state.user_query or "")
    revised = candidate
    removed = False
    for issue in sorted(issues, key=lambda item: item["start"], reverse=True):
        start, end = issue["start"], issue["end"]
        if optional and issue["reason"] != "unverified_derived_amount":
            before = re.search(r"[（(]\s*$", candidate[:start])
            after = re.match(r"\s*[）)]", candidate[end:])
            if before and after:
                revised = revised[:before.start()] + revised[end + after.end():]
                removed = True
                continue
        if "expected_amount" in issue:
            revised = revised[:start] + format_amount(Decimal(issue["expected_amount"])) + revised[end:]
    if revised == candidate:
        return candidate, report
    checked = check_response(state, revised, guard, cards)
    if not checked.get("passed"):
        return candidate, report
    checked["price_repaired"] = True
    if removed:
        checked["optional_price_removed"] = True
    return revised, checked


def _fallback_facts(state, cards: list[dict]) -> str:
    from app.context.conversation_assembler import _display_product_name
    from app.services.recommendation_brief import seasonal_caution

    brief = {item["product_id"]: item for item in state.recommendation_brief or []}
    lines = []
    for item in cards:
        decision = brief.get(item.get("product_id"), {})
        fragments = [str(item.get("title") or "")]
        fragments.extend(str(e.get("content") or e.get("text") or "") for e in state.evidence_list
                         if e.get("product_id") == item.get("product_id")
                         and (e.get("source_type") or "") in {"facts", "specs", "official_faq"})
        evidence_text = " ".join(fragments)
        reason = ""
        if "内胆" in evidence_text and re.search(r"可拆|可取出", evidence_text):
            reason = "商品资料提到可拆卸内胆，可以优先核对内胆材质和适用温度"
        elif "三合一" in evidence_text:
            reason = "商品标注三合一，适合先比较内胆配置；适用温度仍需核实"
        else:
            features = [label for label in ("防风", "防水", "加绒", "高帮", "防滑", "透气")
                        if label in fragments[0]]
            if features:
                reason = "商品标注" + "、".join(features[:3])
                if any(word in fragments[0] for word in ("羽绒服", "冬装")):
                    reason += "，过冬可优先核对充绒量和穿着场景"
                elif "爬山" in state.user_query or "徒步" in state.user_query:
                    reason += "，出发前可以再核对保暖配置"
        caution = seasonal_caution(state, item)
        if not caution and decision.get("evidence_label") == "信息有限":
            caution = "部分规格缺少可核实的资料"
        price = f"（¥{Decimal(str(item['price'])):.2f}）" if item.get("price") is not None else ""
        fact = "。".join(filter(None, (reason, caution))).rstrip("。")
        lines.append(f"- {_display_product_name(item)}{price}" + (f"：{fact}。" if fact else ""))
    seasonal_alternatives = [
        item for item in state.retrieved_products or []
        if item.get("product_id") in state.alternative_product_ids and seasonal_caution(state, item)
    ]
    if seasonal_alternatives:
        name = _display_product_name(seasonal_alternatives[0])
        lines.append(f"备选「{name}」的保暖能力需要另行确认。")
    return "可以按这几款的已知信息来选：\n" + "\n".join(lines)


def finalize_response(state, candidate: str, guard, *, cards: list[dict] | None = None,
                      source: str = "") -> str:
    products = state.retrieved_products or []
    if cards is None:
        cards, _ = build_recommendation_brief(state)
    candidate, references_valid = resolve_price_refs(candidate.strip(), cards)
    if references_valid:
        report = check_response(state, candidate, guard, cards)
        candidate, report = repair_price_text(state, candidate, guard, cards, report)
    else:
        report = {"passed": False, "failure_source": "response_guard", "failure_reasons": ["invalid_price_reference"],
                  "guard_issues": [{"check": "price", "reason": "invalid_price_reference"}]}
    if state.needs_clarification and state.clarification_question:
        answer = candidate.strip() if (candidate.strip() and report.get("passed")) else state.clarification_question
    elif candidate.strip() and report.get("passed") and (cards or not products):
        answer = candidate.strip()
    else:
        report["fallback_used"] = True
        if cards:
            answer = _fallback_facts(state, cards)
        elif state.needs_clarification and state.clarification_question:
            answer = state.clarification_question
        else:
            goal = (getattr(state.retrieval_plan, "rewritten_query", "") or state.constraints.category or "").strip()
            answer = (
                f"这次没找到完全符合「{goal}」的商品，要不要告诉我大概预算或更宽松一点的方向，我帮你重新挑？"
                if goal
                else "这次还没定位到你想看的商品～告诉我品类（比如零食、耳机、护肤）或预算，我马上帮你挑！"
            )
    state.harness_report = report
    if source:
        report["answer_source"] = source
        logger.info("Answer delivery source=%s cards=%d repaired=%s fallback=%s reasons=%s",
                    source, len(cards), bool(report.get("price_repaired")), bool(report.get("fallback_used")),
                    report.get("failure_reasons", []))
    state.answer = answer
    return answer

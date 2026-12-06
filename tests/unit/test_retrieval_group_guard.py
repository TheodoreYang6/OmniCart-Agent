from app.schemas.workflow import WorkflowState
from app.verification.response_guard import ResponseGuard


def _state(answer: str) -> WorkflowState:
    return WorkflowState(
        user_query="想喝低糖饮料",
        answer=answer,
        retrieved_products=[{
            "product_id": "tea", "brand": "东方树叶", "title": "0糖茶", "price": 10,
            "product_facts": [{"fact_key": "nutrition.zero_sugar"}],
        }, {
            "product_id": "snack", "brand": "三只松鼠", "title": "低脂零食", "price": 12,
            "product_facts": [{"fact_key": "nutrition.low_fat"}],
        }],
        primary_product_ids=["tea", "snack"],
        answer_cited_pids=["tea", "snack"],
        alternative_product_ids=[],
        retrieval_groups=[
            {"group_id": "g1", "role": "饮品", "status": "matched", "product_ids": ["tea"]},
            {"group_id": "g2", "role": "零食", "status": "matched", "product_ids": ["snack"]},
        ],
    )


def test_guard_rejects_weight_outcome_claims():
    state = _state("东方树叶0糖茶 ¥10，喝它保证不长胖。三只松鼠低脂零食 ¥12。")
    report = ResponseGuard().check(state)
    assert not report["health_claim_safe"]
    assert not state.harness_report["passed"]


def test_guard_rejects_missing_matched_group_from_delivery():
    state = _state("东方树叶0糖茶 ¥10，适合控糖。")
    state.primary_product_ids = ["tea"]
    state.answer_cited_pids = ["tea"]
    report = ResponseGuard().check(state)
    assert not report["group_coverage"]


def test_guard_allows_general_advice_and_truthful_disclaimers():
    state = _state("选饮品可以先看营养标签，零食留意每份的分量。不承诺减肥效果。")
    ResponseGuard().check(state)
    assert state.harness_report["passed"]


def test_guard_allows_honest_empty_results_and_rejects_specific_invented_recommendations():
    state = WorkflowState(answer="没找到合适的款，我可以推荐你先放宽预算。")
    ResponseGuard().check(state)
    assert state.harness_report["passed"]
    state.answer = "推荐小米 Buds A999，售价 ¥199。"
    ResponseGuard().check(state)
    assert not state.harness_report["passed"]

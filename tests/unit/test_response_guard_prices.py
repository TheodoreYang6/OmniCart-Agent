from app.schemas.workflow import WorkflowState
from app.verification.response_guard import ResponseGuard


def test_price_guard_checks_the_third_delivered_product_too():
    products = [
        {"product_id": "p1", "brand": "甲", "title": "甲耳机A100", "price": 100},
        {"product_id": "p2", "brand": "乙", "title": "乙耳机B200", "price": 200},
        {"product_id": "p3", "brand": "丙", "title": "丙耳机C300", "price": 300},
    ]
    state = WorkflowState(retrieved_products=products, primary_product_ids=["p1", "p2", "p3"])

    assert not ResponseGuard()._check_price("甲 A100 ¥100，乙 B200 ¥200，丙 C300 ¥999", products)


def test_three_in_one_and_explicit_sku_check_bound_price():
    cards = [
        {"product_id": "trail", "title": "探路者极光系列三合一", "brand": "探路者", "price": 499,
         "skus": [{"properties": {"颜色": "蓝色"}, "price": 499},
                  {"properties": {"颜色": "黑色"}, "price": 599}]},
        {"product_id": "snow", "title": "凯乐石极光Pro二代", "brand": "凯乐石", "price": 899},
    ]
    issues = []
    assert not ResponseGuard._check_price("探路者极光系列三合一 ¥899", cards, issues=issues)
    assert issues[0]["product_id"] == "trail"
    assert not ResponseGuard._check_price("探路者三合一 ¥899 起", cards)
    assert not ResponseGuard._check_price("探路者蓝色 ¥599", cards)
    assert ResponseGuard._check_price("探路者蓝色 ¥499", cards)


def test_followup_ordinal_uses_the_order_the_user_saw():
    from app.verification.response_delivery import finalize_response

    first = {"product_id": "a", "title": "太平鸟轻量冲锋衣", "brand": "太平鸟", "price": 399}
    second = {"product_id": "b", "title": "探路者三合一冲锋衣", "brand": "探路者", "price": 499}
    state = WorkflowState(
        user_query="第二款适合我吗？", retrieved_products=[second],
        chat_context={"snapshot": {"last_products": [first, second]}, "recent": []},
    )
    answer = "第二款可以优先确认内胆配置。"
    assert finalize_response(state, answer, ResponseGuard(), cards=[second]) == answer
    assert state.harness_report["passed"]


def test_drop_only_wrong_optional_parenthetical_price_and_keep_the_advice():
    from app.verification.response_delivery import finalize_response

    card = {"product_id": "a", "title": "探路者三合一冲锋衣", "brand": "探路者", "price": 499}
    state = WorkflowState(user_query="选哪件爬山穿", retrieved_products=[card])
    answer = "探路者三合一冲锋衣（¥899）可以优先比较，记得核对内胆。"
    assert finalize_response(state, answer, ResponseGuard(), cards=[card]) == (
        "探路者三合一冲锋衣可以优先比较，记得核对内胆。"
    )
    assert state.harness_report["optional_price_removed"]


def test_repair_named_price_without_touching_an_identical_budget():
    from app.verification.response_delivery import finalize_response

    card = {"product_id": "p1", "title": "Nike Pegasus 40 跑鞋", "brand": "Nike", "price": 649}
    state = WorkflowState(user_query="预算699元，Nike Pegasus 40多少钱？", retrieved_products=[card])
    answer = "按你的¥699预算，Nike Pegasus 40 报价大约 ¥699 左右，日常慢跑可以先试穿。"
    guard = ResponseGuard()
    assert not guard._check_price(answer, [card], user_query=state.user_query)
    assert finalize_response(state, answer, guard, cards=[card]) == (
        "按你的¥699预算，Nike Pegasus 40 报价大约 ¥649.00 左右，日常慢跑可以先试穿。"
    )
    assert state.harness_report["price_repaired"]


def test_sku_price_reference_is_resolved_and_unknown_reference_is_never_delivered():
    from app.verification.response_delivery import finalize_response

    card = {"product_id": "p1", "title": "理肤泉 B5 面霜", "brand": "理肤泉", "price": 199,
            "skus": [{"properties": {"容量": "40ml"}, "price": 199},
                     {"properties": {"容量": "50ml"}, "price": 239}]}
    state = WorkflowState(user_query="理肤泉50ml多少钱？", retrieved_products=[card])
    assert finalize_response(state, "理肤泉 50 ml [[价:1:2]]。", ResponseGuard(), cards=[card]) == "理肤泉 50 ml ¥239.00。"
    answer = finalize_response(state, "理肤泉 50 ml [[价:1:9]]。", ResponseGuard(), cards=[card])
    assert "[[价:" not in answer and state.harness_report["fallback_used"]
    assert state.harness_report["failure_reasons"] == ["invalid_price_reference"]

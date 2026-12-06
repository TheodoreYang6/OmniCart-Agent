"""User isolation and checked delivery against a migrated PostgreSQL database."""

from secrets import token_hex

import httpx
import pytest

from app.api import agent_stream
from app.core.config import settings
from app.core.database import get_session_sync
from app.framework.tools import ToolContext
from app.main import app
from app.providers.tools.order import OrderCancelTool, OrderDetailTool
from app.repositories.conversation_repo import get_conversation_repo
from app.repositories.order_repo import get_order_repo
from app.schemas.workflow import WorkflowState
from app.services.checkout_service import persist_order
from app.workflow import graph

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not settings.use_postgres, reason="requires PostgreSQL")]


def _chat_result(response):
    import json

    block = next(part for part in response.text.split("\n\n") if part.startswith("event: result\n"))
    return json.loads(block.split("data: ", 1)[1])


@pytest.mark.asyncio(loop_scope="module")
async def test_chat_cart_retry_replays_committed_result_and_binds_actual_display(monkeypatch):
    import asyncio
    from uuid import uuid4

    from app.models.product import ProductModel
    from app.services.chat_shopping_intent import ShoppingIntent
    from app.services.conversation_service import get_conversation_service

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
        user_id = await _buyer(client)
        service = get_conversation_service()
        sid = token_hex(8)
        cid = (await service.aget_or_create(user_id=user_id, session_id=sid))["conversation_id"]
        first, second = token_hex(8), token_hex(8)
        async with get_session_sync()() as session:
            session.add_all([
                ProductModel(product_id=first, title="白杯", brand="QA", category="家居", base_price=25, skus=[]),
                ProductModel(product_id=second, title="蓝杯", brand="QA", category="家居", base_price=26, skus=[]),
            ])
            await session.commit()
        await service.aupdate_context_snapshot(cid, {
            "last_products": [{"product_id": second, "title": "错误排序"}, {"product_id": first, "title": "白杯"}],
        }, user_id=user_id)
        await service.aappend_assistant_message(
            cid, user_id, sid, "推荐两款杯子", product_refs=[first, second],
            metadata={"displayed_products": [
                {"product_id": first, "title": "白杯"}, {"product_id": second, "title": "蓝杯"},
            ]},
        )
        await service.aappend_user_message(cid, user_id, sid, "把第二款加进去")

        async def interpret(message, context):
            assert sum(row["text"] == message for row in context["recent"]) == 1
            assert context["products"]["p2"]["title"] == "蓝杯"
            return ShoppingIntent(action="cart.add", product=["p2"])

        monkeypatch.setattr("app.services.chat_shopping_router.understand_shopping_turn", interpret)
        body = {"conversation_id": cid, "session_id": sid, "message": "把第二款加进去", "turn_id": uuid4().hex}
        replies = await asyncio.gather(*[client.post("/api/recommend/stream", json=body) for _ in range(2)])
        assert all(_chat_result(reply)["shop_status"] == "success" for reply in replies)
        assert _chat_result(await client.post("/api/recommend/stream", json=body))["shop_status"] == "success"
        changed = await client.post("/api/recommend/stream", json={**body, "message": "清空购物车"})
        assert _chat_result(changed)["shop_status"] == "failed"
        items = (await client.get("/api/cart")).json()["items"]
        assert [(item["product_id"], item["quantity"]) for item in items] == [(second, 1)]


@pytest.mark.asyncio(loop_scope="module")
async def test_chat_finds_manual_payment_and_checks_selected_order_ownership(monkeypatch):
    from app.models.product import ProductModel
    from app.services.chat_shopping_intent import ShoppingIntent

    monkeypatch.setattr(settings, "report_payment_mode", "demo")

    async def interpret(*_):
        return ShoppingIntent(action="payment.status")

    monkeypatch.setattr("app.services.chat_shopping_router.understand_shopping_turn", interpret)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as buyer, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        await _buyer(buyer)
        await _buyer(other)
        product_id = token_hex(8)
        async with get_session_sync()() as session:
            session.add(ProductModel(product_id=product_id, title="测试水杯", brand="QA", category="家居",
                                     base_price=25, skus=[]))
            await session.commit()
        await buyer.post("/api/addresses", json={
            "name": "测试", "phone": "13800000001", "province": "上海市", "city": "上海市",
            "district": "浦东新区", "detail": "测试路1号", "is_default": True,
        })
        item_id = (await buyer.post("/api/cart/items", json={"product_id": product_id})).json()["cart_item_id"]
        order_id = (await buyer.post("/api/cart-payments/orders", json={"item_ids": [item_id]})).json()["order_id"]
        path = f"/api/cart-payments/orders/{order_id}"
        for command in ("confirm", "demo-pay"):
            assert (await buyer.post(f"{path}/{command}", json={"confirmed": True})).is_success
        query = {"session_id": token_hex(8), "message": "我付了", "cart_payment": True}
        result = _chat_result(await buyer.post("/api/recommend/stream", json=query))
        assert "付款成功" in result["answer"] and order_id in result["actions"][0]["route"]
        result = _chat_result(await other.post("/api/recommend/stream", json={
            **query, "payment_order_id": order_id, "check_payment_order": True,
        }))
        assert result["shop_status"] == "failed"


async def _buyer(client):
    response = await client.post("/api/auth/register", json={
        "username": "qa_" + token_hex(8), "password": token_hex(16),
    })
    assert response.status_code == 200
    return response.json()["user_id"]


@pytest.mark.asyncio(loop_scope="module")
async def test_one_cent_chat_trial_does_not_require_address_or_change_cart(monkeypatch):
    monkeypatch.setattr(settings, "report_payment_mode", "demo")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as buyer:
        await _buyer(buyer)
        result = _chat_result(await buyer.post("/api/recommend/stream", json={
            "message": "测试支付功能", "session_id": token_hex(8), "cart_payment": True,
        }))
        card = result["shop_card"]
        assert card["kind"] == "product_payment"
        assert card["payload"]["amount_fen"] == 1
        assert card["payload"]["item"]["product_id"] == "omi-payment-trial"
        assert not result["actions"]
        path = "/api/cart-payments/orders/" + card["payload"]["order_id"]
        assert (await buyer.get(path)).json()["address"] == {}
        for method in ("confirm", "demo-pay"):
            assert (await buyer.post(f"{path}/{method}", json={"confirmed": True})).is_success
        assert (await buyer.get("/api/cart")).json()["items"] == []
        assert len((await buyer.get("/api/orders")).json()["orders"]) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_two_buyers_cannot_read_or_mutate_each_others_data(monkeypatch):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as owner, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        user_a, user_b = await _buyer(owner), await _buyer(other)
        oid = await persist_order(user_a, [{"product_id": "qa", "title": "QA", "price": 3, "quantity": 1}], 3)
        conv = await get_conversation_repo().acreate(user_a, "qa-" + token_hex(6))
        cid = conv.conversation_id
        ctx = ToolContext(user_id=user_b)
        assert not (await OrderDetailTool().run(ctx, oid)).ok
        assert not (await OrderCancelTool().run(ctx, oid)).ok
        assert (await get_order_repo().aget(oid, user_id=user_a))["status"] == "pending"
        repo = get_conversation_repo()
        assert await repo.aupdate(cid, user_id=user_b, title="mutated") is None
        with pytest.raises(LookupError):
            await repo.aappend_message(cid, user_b, "foreign", "assistant", "foreign")
        assert (await other.get(f"/api/conversations/{cid}/messages")).status_code == 404
        assert (await other.put(f"/api/preferences?conversation_id={cid}", json={"budget_max": 1})).status_code == 404
        assert (await other.delete(f"/api/conversations/{cid}")).status_code == 404
        assert (await owner.get(f"/api/conversations/{cid}")).json()["title"] == conv.title
        assert (await owner.get(f"/api/conversations/{cid}/messages")).json()["messages"] == []
        for method, endpoint in [
            ("GET", "/api/observability/traces"), ("DELETE", "/api/observability/traces"),
            ("POST", "/api/eval/run"), ("POST", "/api/eval/rag/experiment"),
            ("GET", "/eval"), ("POST", "/api/admin/payments/reconcile"),
        ]:
            assert (await other.request(method, endpoint, json={})).status_code == 403
        monkeypatch.setattr(settings, "admin_user_ids", user_a)
        assert (await owner.get("/api/observability/traces")).status_code == 200
        assert (await OrderCancelTool().run(ToolContext(user_id=user_a), oid)).ok


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("bad_text", [
    "小米 Buds A100 只要 ¥99.99",
    "小米 Buds A100 ¥199.90，也可以买苹果 AirPods Z500 ¥199.90",
    "小米 Buds A100 ¥199.90，也可以买小米 Buds A999 ¥199.90",
    "小米 Buds A100 ¥199.90，可以降低血糖",
])
@pytest.mark.parametrize("draft_ready", [False, True])
async def test_guarded_stream_and_history_match(monkeypatch, bad_text, draft_ready):
    async def fake_workflow(**_):
        return WorkflowState(
            intent="recommend", answer=bad_text if draft_ready else "", retrieved_products=[
                {"product_id": "qa-p1", "title": "小米 Buds A100 蓝牙耳机", "brand": "小米", "price": 199.9,
                 "filter_bucket": "primary"},
                {"product_id": "qa-p2", "title": "苹果 AirPods Z500", "brand": "Apple", "price": 199.9,
                 "filter_bucket": "excluded"},
            ], structured_retrieval_report={"version": "v9"},
        )

    generation_calls = 0

    async def generate(_):
        nonlocal generation_calls
        generation_calls += 1
        yield "可以先看小米 Buds A100，标价 [[价:1]]，适合通勤时核对佩戴尺寸。" if draft_ready else bad_text

    from types import SimpleNamespace
    from json import loads
    monkeypatch.setattr(agent_stream, "run_workflow", fake_workflow)
    monkeypatch.setattr(graph, "get_response_agent", lambda: SimpleNamespace(generate_stream=generate))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        await _buyer(client)
        response = await client.post("/api/recommend/stream", json={"message": "推荐耳机", "session_id": token_hex(6)})
        assert response.status_code == 200
        events = [(event.removeprefix("event: "), loads(data.removeprefix("data: ")))
                  for block in response.text.strip().split("\n\n") if block.startswith("event:")
                  for event, data in [block.splitlines()]]
        types = [name for name, _ in events]
        checking = next(i for i, (name, payload) in enumerate(events)
                        if name == "stage" and payload["stage"] == "checking")
        tokens = [i for i, name in enumerate(types) if name == "token"]
        assert len(tokens) > 1
        assert checking < tokens[0] < tokens[-1] < types.index("recommendations") < types.index("result")
        assert generation_calls == 1
        result = next(payload for name, payload in events if name == "result")
        body = "".join(payload["text"] for name, payload in events if name == "token")
        assert bad_text not in body and body == result["answer"]
        assert "¥199.90" in body and "[[价:" not in body
        if draft_ready:
            assert "适合通勤时核对佩戴尺寸" in body
            assert not result["harness_report"].get("fallback_used")
        elif "¥99.99" in bad_text:
            assert result["harness_report"]["price_repaired"] and "只要" in body
        else:
            assert result["harness_report"]["fallback_used"]
        history = await client.get("/api/conversations/" + result["conversation_id"] + "/messages")
        assert history.json()["messages"][-1]["content"] == body


@pytest.mark.asyncio(loop_scope="module")
async def test_alipay_replay_and_verified_refunds(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy import func, select

    from app.api import report_payments
    from app.models.order import OrderModel
    from app.models.report_order import AlipayRefundModel, ReportOrderModel
    from app.services import alipay_refunds, payment_settlement

    now = datetime.now(timezone.utc)
    order_id, trade_no = token_hex(16), token_hex(16)
    provider = SimpleNamespace(
        app_id="qa-app", seller_id="qa-seller", verify_notification=lambda fields: fields.get("sign") == "fixture",
        query_refund=AsyncMock(), query=AsyncMock(), close=AsyncMock(),
    )
    monkeypatch.setattr(settings, "report_payment_mode", "sandbox")
    for module in (report_payments, alipay_refunds, payment_settlement):
        monkeypatch.setattr(module, "_provider", lambda: provider)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        user = await _buyer(client)
        monkeypatch.setattr(settings, "admin_user_ids", user)
        async with get_session_sync()() as session:
            session.add(ReportOrderModel(
                order_id=order_id, user_id=user, kind="cart", amount_fen=300,
                channel="alipay", environment="sandbox", app_id=provider.app_id, seller_id=provider.seller_id,
                status="pending", report={"items": [], "address": {}, "item_versions": {}},
                created_at=now - timedelta(minutes=30), expires_at=now - timedelta(minutes=1),
            ))
            await session.commit()

        waiting = {"code": "10000", "out_trade_no": order_id, "total_amount": "3.00", "trade_status": "WAIT_BUYER_PAY"}
        provider.query.side_effect = [waiting, {**waiting, "trade_status": "TRADE_CLOSED"}]
        endpoint = "/api/cart-payments/orders/" + order_id
        assert (await client.post(endpoint + "/refresh")).json()["status"] == "closed"
        provider.close.assert_awaited_once_with(order_id)

        fields = {
            "app_id": provider.app_id, "seller_id": provider.seller_id, "out_trade_no": order_id,
            "total_amount": "3.00", "trade_no": trade_no, "trade_status": "TRADE_SUCCESS", "sign": "fixture",
        }
        responses = await asyncio.gather(*(
            client.post("/api/report-payments/alipay/notify", data=fields) for _ in range(2)
        ))
        assert [response.text for response in responses] == ["success", "success"]
        assert (await client.get(endpoint)).json()["status"] == "paid"
        assert not (await OrderCancelTool().run(ToolContext(user_id=user), order_id)).ok

        refund_url = f"/api/admin/payments/{order_id}/refund/reconcile"
        receipt = {"code": "10000", "out_trade_no": order_id, "trade_no": trade_no}
        provider.query_refund.return_value = {**receipt, "refund_status": "REFUND_PROCESSING"}
        assert (await client.post(refund_url, json={"request_no": "first"})).json()["verified"] is False
        assert (await client.get(endpoint)).json()["status"] == "paid"
        receipt["refund_status"] = "REFUND_SUCCESS"
        provider.query_refund.return_value = {**receipt, "out_request_no": "first", "refund_amount": "1.00"}
        for _ in range(2):
            response = await client.post(refund_url, json={"request_no": "first"})
            assert response.json()["status"] == "partially_refunded"
            assert response.json()["refunded_fen"] == 100
        provider.query_refund.return_value = {**receipt, "out_request_no": "second", "refund_amount": "2.00"}
        assert (await client.post(refund_url, json={"request_no": "second"})).json()["status"] == "refunded"
        assert (await client.get(endpoint)).json()["status"] == "refunded"
        reconciled = await client.post("/api/admin/payments/reconcile", json={"order_ids": [order_id]})
        assert reconciled.json() == [{"order_id": order_id, "status": "refunded"}]
        async with get_session_sync()() as session:
            assert (await session.get(OrderModel, order_id)).status == "refunded"
            assert await session.scalar(select(func.count()).select_from(OrderModel).where(
                OrderModel.order_id == order_id,
            )) == 1
            assert await session.scalar(select(func.count()).select_from(AlipayRefundModel).where(
                AlipayRefundModel.order_id == order_id,
            )) == 2


@pytest.mark.asyncio(loop_scope="module")
async def test_cart_quote_blocks_stale_confirm_and_demo_lifecycle(monkeypatch):
    """确认前变更购物车/地址必须重新报价；demo 支付幂等；过期关单后可重新报价。"""
    from datetime import datetime, timedelta, timezone

    from app.models.product import ProductModel
    from app.models.report_order import ReportOrderModel

    monkeypatch.setattr(settings, "report_payment_mode", "demo")
    product_id = "qa-pay-" + token_hex(6)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        user = await _buyer(client)
        await _buyer(other)
        async with get_session_sync()() as session:
            session.add(ProductModel(
                product_id=product_id, title="QA 支付测试耳机", brand="小米",
                category="数码电子", sub_category="真无线耳机", base_price=199.9, skus=[],
            ))
            await session.commit()

        first_addr = (await client.post("/api/addresses", json={
            "name": "收一", "phone": "13800000001", "province": "上海市", "city": "上海市",
            "district": "浦东新区", "detail": "测试路1号", "is_default": True,
        })).json()["address_id"]
        assert (await client.post("/api/cart/items", json={"product_id": product_id, "quantity": 1})).status_code == 200

        quote = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert quote["status"] == "quoted" and quote["amount_fen"] == 19990
        assert quote["address"]["name"] == "收一"
        order_id = quote["order_id"]
        cart_item = (await client.get("/api/cart")).json()["items"][0]["cart_item_id"]

        # 确认前改数量 → 409 要求重新报价（任何行触碰都会刷新版本号）
        await client.put(f"/api/cart/items/{cart_item}", json={"quantity": 2})
        assert (await client.post(f"/api/cart-payments/orders/{order_id}/confirm", json={"confirmed": True})).status_code == 409

        # 重新报价后，确认前改默认地址 → 同样 409（本轮不动购物车，隔离出地址检测）
        second_quote = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert second_quote["amount_fen"] == 39980  # 数量 2
        await client.post("/api/addresses", json={
            "name": "收二", "phone": "13800000002", "province": "北京市", "city": "北京市",
            "district": "朝阳区", "detail": "测试路2号", "is_default": True,
        })
        assert (await client.post(f"/api/cart-payments/orders/{second_quote['order_id']}/confirm", json={"confirmed": True})).status_code == 409

        # 再次重新报价（地址已稳定）→ 确认放行
        third_quote = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert third_quote["address"]["name"] == "收二"
        confirmed = (await client.post(f"/api/cart-payments/orders/{third_quote['order_id']}/confirm", json={"confirmed": True})).json()
        assert confirmed["status"] == "pending"
        # 重复确认幂等：状态不变、不重复扣款
        assert (await client.post(f"/api/cart-payments/orders/{third_quote['order_id']}/confirm", json={"confirmed": True})).json()["status"] == "pending"

        # 他人无法查看或支付这笔订单
        assert (await other.get(f"/api/cart-payments/orders/{third_quote['order_id']}")).status_code == 404
        assert (await other.post(f"/api/cart-payments/orders/{third_quote['order_id']}/demo-pay", json={"confirmed": True})).status_code == 404

        paid = (await client.post(f"/api/cart-payments/orders/{third_quote['order_id']}/demo-pay", json={"confirmed": True})).json()
        assert paid["status"] == "paid" and paid["trade_no"]
        assert (await client.post(f"/api/cart-payments/orders/{third_quote['order_id']}/demo-pay", json={"confirmed": True})).json()["status"] == "paid"

        # 履约一致性：购物车清空、订单带收货地址
        assert (await client.get("/api/cart")).json()["items"] == []
        order = (await client.get("/api/orders")).json()["orders"][0]
        assert order["order_id"] == third_quote["order_id"] and order["status"] == "paid"
        assert order["shipping_address"]["name"] == "收二"

        # 过期关单后可重新报价：旧单 closed，新单 quoted
        assert (await client.post("/api/cart/items", json={"product_id": product_id, "quantity": 1})).status_code == 200
        second = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        async with get_session_sync()() as session:
            row = await session.get(ReportOrderModel, second["order_id"])
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await session.commit()
        assert (await client.post(f"/api/cart-payments/orders/{second['order_id']}/confirm", json={"confirmed": True})).status_code == 409
        # quoted 单未开过收银台，refresh 原样返回；它不阻塞重新报价
        assert (await client.post(f"/api/cart-payments/orders/{second['order_id']}/refresh")).json()["status"] == "quoted"

        # pending 过期：refresh 由 demo 本地核销关单，之后可重新报价
        third = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert third["status"] == "quoted" and third["order_id"] != second["order_id"]
        assert (await client.post(f"/api/cart-payments/orders/{third['order_id']}/confirm", json={"confirmed": True})).json()["status"] == "pending"
        async with get_session_sync()() as session:
            row = await session.get(ReportOrderModel, third["order_id"])
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await session.commit()
        assert (await client.post(f"/api/cart-payments/orders/{third['order_id']}/confirm", json={"confirmed": True})).status_code == 409
        assert (await client.post(f"/api/cart-payments/orders/{third['order_id']}/refresh")).json()["status"] == "closed"
        fourth = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert fourth["status"] == "quoted" and fourth["order_id"] != third["order_id"]

        # A pending demo order must not be reused after switching to Alipay.
        from types import SimpleNamespace
        from app.services import checkout_payment

        demo_id = fourth["order_id"]
        assert (await client.post(f"/api/cart-payments/orders/{demo_id}/confirm", json={"confirmed": True})).json()["status"] == "pending"
        monkeypatch.setattr(settings, "report_payment_mode", "sandbox")
        monkeypatch.setattr(checkout_payment, "cart_provider", lambda: SimpleNamespace(app_id="sandbox", seller_id="merchant"))
        assert (await client.get("/api/cart-payments/active")).json() is None
        sandbox = (await client.post("/api/cart-payments/orders", json={"item_ids": []})).json()
        assert sandbox["mode"] == "sandbox" and sandbox["order_id"] != demo_id
        assert (await client.get(f"/api/cart-payments/orders/{demo_id}")).json()["status"] == "closed"


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("kind", ["cart", "report"])
async def test_buyer_can_recover_provider_payment_for_closed_order(monkeypatch, kind):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.models.report_order import ReportOrderModel
    from app.services import payment_settlement

    order_id, trade_no = token_hex(16), token_hex(16)
    trade = {
        "code": "10000", "out_trade_no": order_id, "total_amount": "1.99",
        "trade_status": "TRADE_SUCCESS", "trade_no": trade_no,
    }
    provider = SimpleNamespace(app_id="qa-app", seller_id="qa-seller", query=AsyncMock(return_value=trade))
    monkeypatch.setattr(settings, "report_payment_mode", "sandbox")
    monkeypatch.setattr(payment_settlement, "_provider", lambda: provider)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as buyer, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        user_id = await _buyer(buyer)
        await _buyer(other)
        now = datetime.now(timezone.utc)
        payload = (
            {"items": [], "address": {}, "item_versions": {}}
            if kind == "cart"
            else {"category": "headphones", "budget_fen": 10000, "candidate_count": 2}
        )
        async with get_session_sync()() as session:
            session.add(ReportOrderModel(
                order_id=order_id, user_id=user_id, kind=kind, channel="web", environment="sandbox",
                app_id=provider.app_id, seller_id=provider.seller_id, status="closed", amount_fen=199,
                report=payload, created_at=now - timedelta(hours=1), expires_at=now - timedelta(minutes=30),
            ))
            await session.commit()

        endpoint = f"/api/{kind}-payments/orders/{order_id}/refresh"
        assert (await other.post(endpoint)).status_code == 404
        provider.query.assert_not_awaited()
        response = await buyer.post(endpoint)
        assert response.status_code == 200
        assert response.json()["status"] == "paid"
        assert response.json()["trade_no"] == trade_no
        provider.query.assert_awaited_once_with(order_id)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(("gateway_status", "different_items"), [
    ("TRADE_SUCCESS", False), ("TRADE_SUCCESS", True), ("TRADE_CLOSED", False),
])
async def test_expired_cart_stays_pending_until_alipay_confirms(monkeypatch, gateway_status, different_items):
    """An outage cannot free the payment slot while the original charge is uncertain."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.models.product import ProductModel
    from app.models.report_order import ReportOrderModel
    from app.services import checkout_payment as checkout_payment_module
    from app.services import payment_settlement

    product_id = "qa-pay-" + token_hex(6)
    provider = SimpleNamespace(
        app_id="qa-app",
        seller_id="qa-seller",
        query=AsyncMock(side_effect=httpx.ConnectError("gateway down")),
        checkout_url=lambda order: "https://example.invalid/checkout",
    )
    monkeypatch.setattr(settings, "report_payment_mode", "sandbox")
    monkeypatch.setattr(checkout_payment_module, "_provider", lambda: provider)
    monkeypatch.setattr(payment_settlement, "_provider", lambda: provider)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
        user = await _buyer(client)
        async with get_session_sync()() as session:
            session.add(ProductModel(
                product_id=product_id, title="QA 支付测试耳机", brand="小米",
                category="数码电子", sub_category="真无线耳机", base_price=199.9, skus=[],
            ))
            await session.commit()
        assert (await client.post("/api/addresses", json={
            "name": "收三", "phone": "13800000003", "province": "广州市", "city": "广州市",
            "district": "天河区", "detail": "测试路3号", "is_default": True,
        })).status_code == 200
        assert (await client.post("/api/cart/items", json={"product_id": product_id, "quantity": 1})).status_code == 200

        quote_path = "/api/cart-payments/orders"
        sale = await client.post(quote_path, json={"item_ids": []})
        alternative = await client.post(quote_path, json={"item_ids": []})
        stale_id = sale.json()["order_id"]
        stale_url = f"{quote_path}/{stale_id}"
        alternative_url = f"{quote_path}/{alternative.json()['order_id']}"
        assert (await client.post(stale_url + "/confirm", json={"confirmed": True})).status_code == 200
        same_cart = await client.post(quote_path, json={"item_ids": []})
        assert same_cart.status_code == 201 and same_cart.json()["order_id"] == stale_id
        extra_id = product_id + "-extra"
        async with get_session_sync()() as session:
            session.add(ProductModel(
                product_id=extra_id, title="QA 新增结算商品", brand="小米",
                category="数码电子", sub_category="真无线耳机", base_price=2000, skus=[],
            ))
            await session.commit()
        extra = await client.post("/api/cart/items", json={"product_id": extra_id, "quantity": 1})
        assert extra.status_code == 200
        mismatch = await client.post(quote_path, json={"item_ids": []})
        assert mismatch.status_code == 409
        assert "¥199.90" in mismatch.json()["detail"] and "¥2,199.90" in mismatch.json()["detail"]
        assert (await client.get(stale_url)).json()["status"] == "pending"
        if not different_items:
            assert (await client.delete(f"/api/cart/items/{extra.json()['cart_item_id']}")).is_success
        async with get_session_sync()() as session:
            stale = await session.get(ReportOrderModel, stale_id)
            stale.expires_at = datetime.now(timezone.utc) - timedelta(minutes=10)
            await session.commit()

        assert (await client.post(quote_path, json={"item_ids": []})).status_code == 502
        assert (await client.get(stale_url)).json()["status"] == "pending"
        assert (await client.get("/api/cart-payments/active")).json()["order_id"] == stale_id
        assert (await client.post(alternative_url + "/confirm", json={"confirmed": True})).status_code == 409

        provider.query.side_effect = None
        provider.query.return_value = {
            "code": "10000", "out_trade_no": stale_id, "total_amount": "199.90",
            "trade_status": gateway_status, "trade_no": token_hex(16),
        }
        items = [extra.json()["cart_item_id"]] if different_items else []
        retry = await client.post(quote_path, json={"item_ids": items})
        assert retry.status_code == 201
        if gateway_status == "TRADE_SUCCESS":
            if different_items:
                assert retry.json()["order_id"] != stale_id
                assert retry.json()["status"] == "quoted"
                assert retry.json()["amount_fen"] == 200000
            else:
                assert retry.json()["order_id"] == stale_id
                assert retry.json()["status"] == "paid"
            assert (await client.post(alternative_url + "/confirm", json={"confirmed": True})).status_code == 409
            orders = (await client.get("/api/orders")).json()["orders"]
            assert [(order["order_id"], order["status"]) for order in orders] == [(stale_id, "paid")]
        else:
            assert (await client.get(stale_url)).json()["status"] == "closed"
            assert retry.json()["order_id"] != stale_id
            assert retry.json()["status"] == "quoted"
            replacement_url = f"{quote_path}/{retry.json()['order_id']}"
            assert (await client.post(replacement_url + "/confirm", json={"confirmed": True})).status_code == 200


@pytest.mark.asyncio(loop_scope="module")
async def test_cart_sku_selection_is_atomic_across_chat_and_web(monkeypatch):
    import asyncio

    from app.models.product import ProductModel
    from app.services.conversation_service import get_conversation_service
    from app.services.chat_shopping_intent import ShoppingIntent
    from app.services.chat_shopping_router import run_shopping_turn

    product_id = "qa-sku-" + token_hex(6)
    selection_id = token_hex(16)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
        user_id = await _buyer(client)
        conversation = get_conversation_service()
        sid = token_hex(8)
        state = await conversation.aget_or_create(user_id=user_id, session_id=sid)
        cid = state["conversation_id"]
        async with get_session_sync()() as session:
            session.add(ProductModel(
                product_id=product_id, title="QA 耳机", brand="QA", category="数码电子",
                base_price=199, skus=[
                    {"sku_id": "black", "properties": {"颜色": "黑色"}, "price": 199},
                    {"sku_id": "blue", "properties": {"颜色": "蓝色"}, "price": 199},
                ],
            ))
            await session.commit()
        await conversation.aupdate_context_snapshot(cid, {
            "pending_sku_product": {"selection_id": selection_id, "product_id": product_id, "quantity": 2},
        }, user_id=user_id)

        params = {"conversation_id": cid, "selection_id": selection_id}
        item = {"product_id": product_id, "sku_id": "black"}
        wrong_quantity = await client.post("/api/cart/items", params=params, json={**item, "quantity": 1})
        assert wrong_quantity.status_code == 409

        entered_model = asyncio.Event()
        release_model = asyncio.Event()

        async def interpret(*_):
            entered_model.set()
            await release_model.wait()
            return ShoppingIntent(action="cart.select_sku", sku="s2")

        monkeypatch.setattr("app.services.chat_shopping_router.understand_shopping_turn", interpret)
        selecting = asyncio.create_task(run_shopping_turn(
            ToolContext(user_id=user_id, conversation_id=cid, session_id=sid, args_raw="蓝色"),
            conversation, authenticated=True, payment_available=False,
        ))
        await asyncio.wait_for(entered_model.wait(), timeout=5)
        release_model.set()
        clicked, spoken = await asyncio.gather(
            client.post("/api/cart/items", params=params, json={**item, "quantity": 2}),
            selecting,
        )
        assert (clicked.status_code == 200) != spoken.ok
        cart = (await client.get("/api/cart")).json()
        assert len(cart["items"]) == 1 and cart["items"][0]["quantity"] == 2
        assert cart["items"][0]["sku_id"] == ("black" if clicked.status_code == 200 else "blue")
        replay = await client.post("/api/cart/items", params=params, json={**item, "quantity": 2})
        assert replay.status_code == 409

        await conversation.aupdate_context_snapshot(cid, {
            "pending_sku_product": {"product_id": product_id},
        }, user_id=user_id)
        old_card = {"conversation_id": cid, "selection_id": "legacy"}
        clicks = await asyncio.gather(*[
            client.post("/api/cart/items", params=old_card, json={**item, "quantity": 1})
            for _ in range(2)
        ])
        assert sorted(reply.status_code for reply in clicks) == [200, 409]
        assert len((await client.get("/api/cart")).json()["items"]) == 2


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("reply_with_button", [False, True])
async def test_chat_purchase_review_survives_reload_and_preserves_cart(monkeypatch, reply_with_button):
    import json

    from app.models.product import ProductModel
    from app.services.chat_shopping_intent import ShoppingIntent
    from app.services.conversation_service import get_conversation_service

    monkeypatch.setattr(settings, "report_payment_mode", "demo")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as buyer, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        uid = await _buyer(buyer)
        await _buyer(other)
        sid = token_hex(8)
        conversations = get_conversation_service()
        cid = (await conversations.aget_or_create(user_id=uid, session_id=sid))["conversation_id"]
        first_id, second_id = token_hex(8), token_hex(8)
        async with get_session_sync()() as session:
            session.add_all([
                ProductModel(product_id=first_id, title="QA 水杯", brand="QA", category="家居", base_price=25, skus=[]),
                ProductModel(product_id=second_id, title="QA 耳机", brand="QA", category="数码电子", base_price=199, skus=[
                    {"sku_id": "black", "properties": {"颜色": "黑色"}, "price": 199},
                    {"sku_id": "blue", "properties": {"颜色": "蓝色"}, "price": 219},
                ]),
            ])
            await session.commit()
        await conversations.aappend_assistant_message(
            cid, uid, sid, "找到了两款商品", product_refs=[first_id, second_id],
            metadata={"displayed_products": [
                {"product_id": first_id, "title": "QA 水杯"}, {"product_id": second_id, "title": "QA 耳机"},
            ]},
        )
        assert (await buyer.post("/api/addresses", json={
            "name": "测试", "phone": "13800000001", "province": "上海市", "city": "上海市",
            "district": "浦东新区", "detail": "测试路1号", "is_default": True,
        })).is_success
        added = await buyer.post("/api/cart/items", json={"product_id": first_id, "quantity": 1})
        line = added.json()["cart_item_id"]
        assert (await buyer.put(f"/api/cart/items/{line}", json={"selected": False})).is_success

        async def interpret(message, context):
            if message == "就买刚才第二款，两件":
                assert context["products"]["p2"]["title"] == "QA 耳机"
                return ShoppingIntent(action="payment.quote", purchase_scope="product", product=["p2"], quantity=2)
            if message == "蓝色的":
                assert not reply_with_button, "bound option clicks should bypass model interpretation"
                assert context["purchase_skus"]["b2"] == "蓝色"
                return ShoppingIntent(action="payment.quote", purchase_scope="pending_sku", sku="b2")
            if message == "只结水杯":
                assert context["cart"]["c1"]["selected"] is False
                return ShoppingIntent(action="payment.quote", purchase_scope="cart_item", cart="c1")
            return ShoppingIntent(action="payment.status")

        monkeypatch.setattr("app.services.chat_shopping_router.understand_shopping_turn", interpret)

        async def chat(message, session_id=sid, **binding):
            response = await buyer.post("/api/recommend/stream", json={
                "message": message, "conversation_id": cid, "session_id": session_id, "cart_payment": True,
                **binding,
            })
            assert response.is_success
            event = next(chunk for chunk in response.text.split("\n\n") if chunk.startswith("event: result\n"))
            return json.loads(event.split("data: ", 1)[1])

        first_reply = await chat("就买刚才第二款，两件")
        assert first_reply["shop_status"] == "needs_input"
        assert first_reply["shop_card"]["kind"] == "sku_picker"
        card = first_reply["shop_card"]["payload"]
        assert card["source"] == "purchase" and card["quantity"] == 2
        assert card["skus"][1] == {"sku_id": "blue", "label": "蓝色", "price": 219, "selection_option": "b2"}
        picker = first_reply["actions"][1]
        assert picker["label"] == "选购规格：蓝色" and picker["type"] == "sku_selection"
        assert picker["selection_id"] == card["selection_id"] and picker["selection_option"] == "b2"
        selection = {"selection_id": card["selection_id"], "selection_option": "b2"} if reply_with_button else {}
        selected_reply = await chat("蓝色的", **selection)
        selected = {"selection_id": card["selection_id"], "sku_id": "blue"}
        assert selected_reply["selection_update"] == selected
        review = selected_reply["shop_card"]
        assert review["kind"] == "product_payment"
        review = review["payload"]
        path = "/api/cart-payments/orders/" + review["order_id"]
        order = (await buyer.get(path)).json()
        assert order["conversation_id"] == cid and order["status"] == "quoted" and order["amount_fen"] == 43800
        assert order["items"][0]["sku_id"] == "blue"
        stale = await buyer.post("/api/recommend/stream", json={
            "message": "蓝色", "conversation_id": cid, "session_id": sid, "cart_payment": True,
            "selection_id": picker["selection_id"], "selection_option": picker["selection_option"],
        })
        assert _chat_result(stale)["shop_status"] == "failed"
        assert (await other.get(path)).status_code == 404
        assert (await other.get(f"/api/conversations/{cid}/messages")).status_code == 404
        history = (await buyer.get(f"/api/conversations/{cid}/messages")).json()
        assert any(message["metadata"].get("shop_card", {}).get("payload") == review for message in history["messages"])
        assert any(message["metadata"].get("shop_card") == first_reply["shop_card"] for message in history["messages"])
        assert any(message["metadata"].get("selection_update") == selected for message in history["messages"])
        assert (await buyer.post("/api/cart-payments/orders", json={
            "item_ids": [], "purchase": {"product_id": second_id, "sku_id": "blue"},
        })).status_code == 422
        async with get_session_sync()() as session:
            product = await session.get(ProductModel, second_id)
            original = product.skus
            product.skus = [original[0], {**original[1], "price": 229}]
            await session.commit()
            assert (await buyer.post(path + "/confirm", json={"confirmed": True})).status_code == 409
            repriced = (await buyer.post(path + "/requote")).json()
            assert repriced["amount_fen"] == 45800 and repriced["order_id"] != review["order_id"]
            assert repriced["items"][0]["sku_id"] == "blue" and repriced["items"][0]["quantity"] == 2
            product.skus = original
            await session.commit()
        assert (await buyer.post(path + "/confirm", json={"confirmed": True})).json()["status"] == "pending"
        for _ in range(2):
            assert (await buyer.post(path + "/demo-pay", json={"confirmed": True})).json()["status"] == "paid"
        assert "付款成功" in (await chat("我付完了", token_hex(8)))["answer"]
        assert len((await buyer.get("/api/orders")).json()["orders"]) == 1
        assert [item["cart_item_id"] for item in (await buyer.get("/api/cart")).json()["items"]] == [line]
        targeted = (await chat("只结水杯"))["actions"][0]
        assert (await chat("只结水杯"))["actions"][0] == targeted
        targeted_path = "/api/cart-payments/orders/" + targeted["order_id"]
        assert (await buyer.get(targeted_path)).json()["amount_fen"] == 2500
        assert (await buyer.post(targeted_path + "/confirm", json={"confirmed": True})).json()["status"] == "pending"


@pytest.mark.asyncio(loop_scope="module")
async def test_generate_and_reopen_a_free_shopping_report(monkeypatch):
    from app.models.product import ProductModel

    monkeypatch.setattr(settings, "report_payment_mode", "disabled")
    category = "qa-compare-" + token_hex(6)
    async with get_session_sync()() as session:
        for price in (120, 180):
            session.add(ProductModel(
                product_id=f"{category}-{price}", title=f"测试耳机 {price}", brand="测试",
                category="数码电子", sub_category=category, base_price=price, skus=[],
            ))
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        await _buyer(client)
        await _buyer(other)
        base = "/api/report-payments"
        service = (await client.get(base + "/service")).json()
        assert service["enabled"] and service["mode"] == "free" and service["amount_fen"] == 0
        assert (await client.get("/api/cart-payments/service")).json()["enabled"] is False
        response = await client.post(service["generate_path"], json={"category": category, "budget_fen": 20000})
        assert response.status_code == 201
        report = response.json()
        assert report["mode"] == "free" and report["status"] == "delivered"
        assert report["amount_fen"] == 0 and report["trade_no"] is None and not report["expired"]
        assert len(report["report"]["products"]) == 2
        order_path = f"{base}/orders/{report['order_id']}"
        assert (await client.get(order_path)).json()["report"] == report["report"]
        assert (await client.get(base + "/orders")).json()[0]["order_id"] == report["order_id"]
        assert (await other.get(order_path)).status_code == 404


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("gateway_status", ["TRADE_CLOSED", "TRADE_SUCCESS"])
async def test_cancel_cart_payment_allows_checkout_for_unrelated_items(monkeypatch, gateway_status):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.models.product import ProductModel
    from app.services import checkout_payment, payment_settlement
    from app.services.cart_payment import lock_buyer

    provider = SimpleNamespace(
        app_id="qa-app", seller_id="qa-seller", close=AsyncMock(),
        query=AsyncMock(return_value={"code": "40004", "sub_code": "ACQ.TRADE_NOT_EXIST"}),
        checkout_url=lambda order: "https://example.invalid/checkout",
    )
    monkeypatch.setattr(settings, "report_payment_mode", "sandbox")
    monkeypatch.setattr(checkout_payment, "_provider", lambda: provider)
    monkeypatch.setattr(payment_settlement, "_provider", lambda: provider)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as owner, httpx.AsyncClient(
        transport=transport, base_url="http://local",
    ) as other:
        user_id = await _buyer(owner)
        await _buyer(other)
        products = [token_hex(6), token_hex(6)]
        async with get_session_sync()() as session:
            for product_id, price in zip(products, (720, 2000)):
                session.add(ProductModel(
                    product_id=product_id, title="QA 购物车取消测试", brand="测试",
                    category="数码电子", sub_category="真无线耳机", base_price=price, skus=[],
                ))
            await session.commit()

        assert (await owner.post("/api/addresses", json={
            "name": "收货人", "phone": "13800000003", "province": "广东省", "city": "广州市",
            "district": "天河区", "detail": "测试路3号", "is_default": True,
        })).status_code == 200
        lines = []
        for product_id in products:
            added = await owner.post("/api/cart/items", json={"product_id": product_id, "quantity": 1})
            assert added.is_success
            lines.append(added.json()["cart_item_id"])

        base = "/api/cart-payments/orders"
        quote = await owner.post(base, json={"item_ids": lines[:1]})
        assert quote.status_code == 201
        order_id = quote.json()["order_id"]
        path = f"{base}/{order_id}"
        confirmation = {"confirmed": True}
        assert (await owner.post(path + "/confirm", json=confirmation)).status_code == 200

        assert (await other.post(path + "/cancel", json=confirmation)).status_code == 404
        requested = await owner.post(path + "/cancel", json=confirmation)
        assert requested.status_code == 200 and requested.json()["cancel_requested"]
        assert (await owner.get(path)).json()["status"] == "pending"
        assert (await owner.get("/api/cart-payments/active")).json() is None
        cancellations_path = "/api/cart-payments/cancellations"
        listed = await owner.get(cancellations_path)
        assert listed.headers["Cache-Control"] == "private, no-store"
        assert listed.json() == [{
            "order_id": order_id, "amount_fen": 72000,
            "first_item_title": "QA 购物车取消测试", "item_count": 1,
        }]
        assert (await other.get(cancellations_path)).json() == []
        assert (await other.post(path + "/refresh")).status_code == 404
        assert (await owner.post(path + "/confirm", json=confirmation)).status_code == 409
        blocked = await owner.post(base, json={"item_ids": lines})
        assert blocked.status_code == 409 and "正在取消" in blocked.json()["detail"]
        provider.query.assert_awaited_once_with(order_id)
        provider.close.assert_not_awaited()

        unrelated = await owner.post(base, json={"item_ids": lines[1:]})
        assert unrelated.status_code == 201 and unrelated.json()["amount_fen"] == 200000
        unrelated_path = f"{base}/{unrelated.json()['order_id']}"
        assert (await owner.post(unrelated_path + "/confirm", json=confirmation)).status_code == 200
        assert (await owner.get(path)).json()["status"] == "pending"

        waiting = {
            "code": "10000", "out_trade_no": order_id, "total_amount": "720.00",
            "trade_status": "WAIT_BUYER_PAY",
        }
        provider.query.side_effect = [waiting, {**waiting, "trade_status": gateway_status, "trade_no": token_hex(16)}]
        lock_attempted = asyncio.Event()

        async def observe_lock(session, buyer):
            lock_attempted.set()
            await lock_buyer(session, buyer)

        monkeypatch.setattr(payment_settlement, "lock_buyer", observe_lock)
        async with get_session_sync()() as session:
            await lock_buyer(session, user_id)
            async with asyncio.TaskGroup() as tasks:
                refresh = tasks.create_task(owner.post(path + "/refresh"))
                try:
                    await asyncio.wait_for(lock_attempted.wait(), timeout=5)
                    assert not refresh.done()
                    assert (await owner.get(path)).json()["status"] == "pending"
                finally:
                    await session.rollback()
        settled = refresh.result()
        expected = "paid" if gateway_status == "TRADE_SUCCESS" else "closed"
        assert settled.status_code == 200 and settled.json()["status"] == expected
        assert (await owner.post(path + "/cancel", json=confirmation)).json()["status"] == expected
        assert (await owner.get(cancellations_path)).json() == []
        orders = (await owner.get("/api/orders")).json()["orders"]
        assert [order["order_id"] for order in orders] == ([order_id] if expected == "paid" else [])
        provider.close.assert_awaited_once_with(order_id)

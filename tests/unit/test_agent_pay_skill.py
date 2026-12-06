"""Verify the merchant Skill's boundary with the official Agent Pay CLI."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def skill():
    file = Path(__file__).resolve().parents[2] / "skills" / "omi-product-order" / "scripts" / "product_order.py"
    spec = importlib.util.spec_from_file_location("product_order", file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("valid", [True, False])
def test_handoff_passes_only_signed_gateway_url_and_keeps_payment_link_exact(skill, monkeypatch, valid):
    url = "https://openapi.alipay.com/gateway.do?sign=a%2Bb%3D" if valid else "https://outside.example/gateway.do"
    link = "https://example.invalid/pay?a=%2B%3D#fragment"
    request = Mock(return_value={
        "status": "pending", "mode": "production", "checkout_url": url, "amount_fen": 19901,
        "order_id": "order", "items": [{"title": "蓝杯"}],
    })
    invoke = Mock(return_value=SimpleNamespace(stdout=json.dumps({"paymentLink": link}).encode()))
    monkeypatch.setattr(skill, "request", request)
    monkeypatch.setattr(skill.shutil, "which", lambda _: "alipay-bot.exe")
    monkeypatch.setattr(skill.subprocess, "run", invoke)
    monkeypatch.setenv("OMNICART_ORDER_SESSION_TOKEN", "buyer-session")

    if valid:
        assert skill.handoff("/orders/order") == {"order_id": "order", "paymentLink": link}
        command = invoke.call_args.args[0]
        assert command[1:5] == ["trigger-payment-signal", "--json", "--payment-link", url]
        assert command[-2:] == ["--amount", "199.01"]
        assert "OMNICART_ORDER_SESSION_TOKEN" not in invoke.call_args.kwargs["env"]
    else:
        with pytest.raises(ValueError, match="supported Alipay cashier URL"):
            skill.handoff("/orders/order")
        invoke.assert_not_called()
    request.assert_called_once_with("/orders/order/confirm", auth=True, post=True, body={"confirmed": True})

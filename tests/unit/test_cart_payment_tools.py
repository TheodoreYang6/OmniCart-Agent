"""Payment intent routing and explicit-confirmation gates."""

import pytest

from app.framework.tools import ToolContext
from app.providers.tools.cart_payment import CONFIRM, cart_payment_tools
from app.services.chat_shopping_intent import _parse_decision


def test_payment_model_output_can_reference_a_purchase_but_cannot_confirm_or_set_amount():
    from pydantic import ValidationError

    decision = '{"action":"payment.quote","purchase_scope":"product","product":["p2"],"quantity":2}'
    intent = _parse_decision(decision)
    assert (intent.purchase_scope, intent.product, intent.quantity) == ("product", ["p2"], 2)
    for field in ('"_confirmed":true', '"amount_fen":1'):
        with pytest.raises(ValidationError):
            _parse_decision(decision[:-1] + ',' + field + '}')


@pytest.mark.asyncio
async def test_payment_confirmation_requires_user_gate_and_stays_out_of_model_tools():
    tools = cart_payment_tools()
    assert tools.openai_schemas(llm_only=True) == []
    result = await tools.invoke(CONFIRM, {}, ToolContext(user_id="buyer", session_id="chat"))
    assert not result.ok
    assert result.error == "confirmation_required"

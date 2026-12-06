"""Commit and replay chat cart actions at the cart transaction boundary."""

from dataclasses import replace

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_session_sync
from app.framework.tools import ToolContext, ToolResult
from app.models.cart_item import ChatCartActionModel
from app.providers.tools import get_tool_registry
from app.services.cart_payment import lock_buyer


async def replay_cart_turn(ctx: ToolContext) -> ToolResult | None:
    if not ctx.turn_id or not settings.use_postgres:
        return None

    async with get_session_sync()() as session:
        records = (await session.scalars(select(ChatCartActionModel).where(
            ChatCartActionModel.user_id == ctx.user_id, ChatCartActionModel.turn_id == ctx.turn_id,
        ).order_by(ChatCartActionModel.step))).all()
        if not records:
            return None
        if any(record.fingerprint != ctx.request_fingerprint for record in records):
            return ToolResult(ok=False, message="本次操作与已提交的请求不一致，请重新核对购物车。")
        results = [ToolResult.model_validate(record.result) for record in records]
        result = results[-1]
        result.message = "\n".join(item.message for item in results)
        if not records[-1].terminal:
            result.message += "\n已恢复这次请求中提交的购物车操作。若还有后续步骤，请重新发出请求。"
        result.data["cart_changed"] = True
        return result


async def invoke_chat_cart(action: str, arguments: dict, ctx: ToolContext, *, suffix: str = "0",
                           last_item: bool = True) -> ToolResult:
    registry = get_tool_registry()
    if not ctx.turn_id or not settings.use_postgres:
        return await registry.invoke(action, arguments, ctx)

    step = f"{ctx.action_step}:{suffix}"
    async with get_session_sync()() as session:
        await lock_buyer(session, ctx.user_id)
        previous = await session.get(ChatCartActionModel, (ctx.user_id, ctx.turn_id, step))
        if previous:
            if (previous.fingerprint != ctx.request_fingerprint or
                    previous.action != action or previous.arguments != arguments):
                return ToolResult(ok=False, message="本次操作与已提交的请求不一致，请重新核对购物车。")
            return ToolResult.model_validate(previous.result)
        previous_execution = await session.scalar(select(ChatCartActionModel.execution_id).where(
            ChatCartActionModel.user_id == ctx.user_id, ChatCartActionModel.turn_id == ctx.turn_id,
        ).limit(1))
        if previous_execution and previous_execution != ctx.execution_id:
            return ToolResult(ok=False, message="已保留原请求提交的购物车操作。请核对后再发出下一步。")
        result = await registry.invoke(action, arguments, replace(ctx, cart_session=session))
        if result.ok and not result.data.get("needs_sku"):
            session.add(ChatCartActionModel(
                user_id=ctx.user_id, turn_id=ctx.turn_id, step=step, fingerprint=ctx.request_fingerprint,
                action=action, arguments=arguments, result=result.model_dump(mode="json"),
                terminal=ctx.action_terminal and last_item,
                execution_id=ctx.execution_id,
            ))
            await session.commit()
        return result

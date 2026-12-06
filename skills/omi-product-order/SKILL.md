---
name: omi-product-order
description: Quote and buy an OmniCart catalog product through Alipay desktop Agent Pay when the user explicitly wants to purchase. Returns the merchant-verified order result.
---

# 欧米商品下单

1. 用户明确表示要买商品时，使用 `python scripts/product_order.py search <商品名称>` 查询。请用户澄清不明确的商品、规格或数量。用 `product <商品ID>` 读取规格，单品默认数量为一。
2. 运行 `python scripts/product_order.py quote <商品ID> --sku <规格ID> --quantity <数量>`。无规格时省略 `--sku`。运行环境提供 `OMNICART_ORDER_BASE_URL` 和用户自己的 `OMNICART_ORDER_SESSION_TOKEN`。如果需要收货地址，请用户到欧米网页维护默认地址，再生成报价。
3. 展示报价中的商品、规格、数量、金额和收货地区。让用户明确确认这笔报价，再运行 `python scripts/product_order.py handoff <本次订单号> --confirmed`。宿主需已安装官方 `alipay-bot` 和支付宝支付处理 Skill。命令使用欧米签名的收银台链接，调用官方 `trigger-payment-signal`，返回 `paymentLink`。
4. 将 `paymentLink` 的原始值交给支付宝支付处理 Skill。由官方 Skill 推进授权和付款。保持链接原样，仅在工具之间传递。原始收银台链接用于官方交接命令。遇到失败、取消或结果不明时，先查现有订单。
5. 运行 `python scripts/product_order.py status <本次订单号>`。状态仍待付款时，可用 `refresh <本次订单号>` 让欧米核验。仅当欧米返回 `paid` 时报告付款成功，并展示订单号、应付金额和交易号。以同一订单号继续跟踪，避免重复下单。

官方商家接入步骤见 [办公端智能体支付](https://aipay.alipay.com/docs/agent-pay/merchant-to-agent-platform.html)。网页支付沙箱链接的办公端接管能力需在宿主中验证。

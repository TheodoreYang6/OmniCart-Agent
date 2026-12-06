# 欧米选购报告与支付宝接入

选购报告按品类和商品预算免费生成，报告记录保留当次的参考价格、常见问答和评价样本。购物车使用支付宝网站收银台，服务端通过验签通知或查单确认订单。实现见 [报告生成](../backend/app/services/shopping_report.py) 和 [购物车支付 API](../backend/app/api/cart_payments.py)。

| 入口 | 交付内容 | 平台接入 |
| --- | --- | --- |
| Web 和外部 Agent 选购报告 | 可重复查看的免费报告 | 欧米报告服务 |
| 对话和购物车结算 | 购物订单和交易状态 | 支付宝电脑网站支付 |
| 欧米到手价比较 | 可在 Agent 中运行的成本对照技能 | Skill Pay 一次性付费，提交技能包后由平台审核并交付 |

## 本地演示

准备有商品数据的 PostgreSQL。已有 OmniCart 数据栈可继续使用。旧版自动建表的数据库请先按下方流程迁移。安装本次新增的 Python 依赖，并从项目根目录运行迁移。

```bash
python -m pip install -r requirements.txt
alembic upgrade head
```

打开 [选购报告](http://127.0.0.1:5173/reports)，登录后选择“真无线耳机”和商品预算 ¥500，再点击“免费生成报告”。完成后可从报告记录重新查看。在对话中说“我想看看选购报告”，也可以打开报告页。

如需演示购物车结算，在本机 `.env` 设置 `OMNICART_REPORT_PAYMENT_MODE=demo`，再用回环地址启动应用。配置项见 [环境变量样例](../.env.example)。

## 升级没有 Alembic 版本记录的旧数据库

已通过 Alembic 管理的数据库直接运行 `alembic upgrade head`。如果旧版应用通过 ORM 自动建表，且 `alembic_version` 不存在或为空，先备份旧库并暂停写入。保留旧库作为回滚来源，在新建的空数据库上运行迁移后导入应用数据。避免用 `alembic stamp` 跳过建表迁移。

以下命令适用于自动建表生成的 PostgreSQL `public` 表结构。把 `LEGACY_DSN` 和 `TARGET_DSN` 分别设置为旧库和新库的 PostgreSQL 连接串（`postgresql://`）。`TARGET_DSN` 必须指向一个空数据库。用 PostgreSQL 16 或更新版本的客户端，且客户端版本不低于源库服务器版本。

```bash
(
  set -e
  umask 077
  DATABASE_URL="postgresql+asyncpg://${TARGET_DSN#postgresql://}" alembic upgrade head
  pg_dump --dbname="$LEGACY_DSN" --data-only --strict-names --no-owner --no-privileges \
    --table=public.users --table=public.addresses --table=public.products --table=public.cart_items \
    --table=public.orders --table=public.conversations --table=public.conversation_messages \
    --table=public.conversation_context_checkpoints --table=public.user_preference_entries \
    --table=public.product_identities --table=public.product_aliases --table=public.product_facts \
    --file=omnicart-legacy-data.sql
  psql --dbname="$TARGET_DSN" -X --single-transaction --set ON_ERROR_STOP=1 \
    --command='ALTER TABLE public.cart_items ALTER COLUMN sku_label DROP NOT NULL' \
    --file=omnicart-legacy-data.sql \
    --command="UPDATE public.cart_items SET sku_label = '' WHERE sku_label IS NULL" \
    --command='ALTER TABLE public.cart_items ALTER COLUMN sku_label SET NOT NULL'
)
```

检查导入命令的退出状态，核对表行数，并验证登录、地址、购物车、历史订单和对话后，再将应用切到新库。数据转储包含账户和收货信息，应按数据库备份保管。如果旧库有手工改过的表结构，先在数据库副本上验证导入。初次迁移和导入时若报错，应用继续使用旧库。

## 购物车与对话支付

登录后保存收货地址，在 [购物车](http://127.0.0.1:5173/cart) 勾选商品并点击“支付宝结算”。核对商品、收货地址和金额，再确认支付。演示环境可点击“模拟付款成功”。付款确认后，订单进入“我的订单”，购物车会移除已付款且未变更的商品行。

在 [欧米对话](http://127.0.0.1:5173/chat) 发送“把勾上的都结了吧”“只结购物车里的蓝杯”，或在推荐后说“就买第二款，两件”。欧米按上下文确定商品。多规格商品先选规格。报价成功后自动弹出核对卡片，点击“确认并前往支付宝”进入官方收银台。支付宝返回后恢复原对话并主动查单，历史消息中的“核对并支付”也能重新打开原订单。价格、规格或收货地址在确认前变动时请重新报价。

购物车沙箱与报告共用 `ALIPAY_NOTIFY_URL`。当前商品库用于演示。接入商户的实际商品目录和履约系统后，才在生产环境开启 `OMNICART_CART_ALLOW_LIVE_PAYMENT=true`。

## 支付宝沙箱

在 [支付宝开放平台沙箱](https://open.alipay.com/develop/sandbox/tool) 取得应用、沙箱卖家 PID 和买家账号。用 PEM 文件保存应用私钥和支付宝公钥，文件放在版本控制之外。应用通过公钥模式执行 RSA2 验签。

```dotenv
OMNICART_REPORT_PAYMENT_MODE=sandbox
ALIPAY_APP_ID=<沙箱应用 ID>
ALIPAY_SELLER_ID=<沙箱卖家 PID>
ALIPAY_PRIVATE_KEY_PATH=/secure/path/sandbox-merchant-private.pem
ALIPAY_PUBLIC_KEY_PATH=/secure/path/sandbox-alipay-public.pem
ALIPAY_WEB_ORIGIN=http://127.0.0.1:5173
```

点击购物车或对话中的“确认并前往支付宝”打开沙箱收银台。付款返回后会触发服务端查单，也可点击“查询支付结果”。参见 [Vibe Pay 网站支付接入指南](https://aipay.alipay.com/docs/vibe-pay/ai-web-app-payment-qianyi/ai-web-app-payment-integration-guide.html)。

有公网 HTTPS 环境时，将 `ALIPAY_NOTIFY_URL` 设置为 `https://你的域名/api/report-payments/alipay/notify`，再验证支付宝异步通知。正式收款需将商户环境改为 `production`，使用已签约的电脑网站支付应用、正式密钥、HTTPS Web 地址和公网通知地址。正式付款由团队在上线验证时确认。

正式环境的购物车结算须经过支付宝。旧版模拟下单 API 和模拟付款工具在 `production` 模式下停用。配置就绪后，先用一笔团队确认的真实商品或服务订单验证收银台、回跳、支付宝查单和异步通知。赛事的生产验收流程见 [Payathon 官网](https://aipay.alipay.com/community/events/payathon-2026)。

沙箱验收需由沙箱买家在收银台付款。分别从对话和购物车启动一笔独立支付，验证返回后的付款状态、交易号及购物车变化。

### 聊天单品支付

登录欧米后发送「测试支付功能」，聊天直接显示 ¥0.01 的欧米支付体验凭证。用户点击「确认并前往支付宝」才进入收银台。凭证为数字商品，无需填写地址。普通商品可以先在聊天中选中商品，再说「就买这款」。如果规格存在歧义，先选规格，再核对内联支付卡。

尚未部署公网 HTTPS 的本机可以用签约应用完成正式联调。设置 `OMNICART_REPORT_PAYMENT_MODE=production`、`OMNICART_CART_ALLOW_LIVE_PAYMENT=true`、`ALIPAY_LOCAL_QUERY_ONLY=true` 和 `ALIPAY_WEB_ORIGIN=http://127.0.0.1:5173`，将 `ALIPAY_NOTIFY_URL` 留空，并使用本机保存的正式应用和商户配置。支付宝在新标签页打开。付款后回原聊天查询结果，欧米通过正式网关的签名查询核验到账并显示交易号。部署公网版本时取消本机模式，配置 HTTPS 回跳和验签通知。

## 办公端 Agent Pay

[欧米商品下单 Skill](../skills/omi-product-order/SKILL.md) 通过欧米的商品和结算接口查询商品、报价并确认订单。宿主安装官方支付宝支付处理 Skill 和 `alipay-bot` 后，为欧米 Skill 提供 `OMNICART_ORDER_BASE_URL` 和买家本人的 `OMNICART_ORDER_SESSION_TOKEN`。用户核对报价后，欧米 Skill 调用 `trigger-payment-signal` 获取 `paymentLink`，交给官方支付处理 Skill。付款后按原订单号向欧米查单。

在用于联调的办公 Agent 宿主中，按官方文档运行 `npx -y @alipay/agent-payment@latest install` 安装支付工具，再将 `skills/omi-product-order` 安装到同一宿主。先用订单查询确认买家会话可用，再发起支付联调。

分别验收网页沙箱和办公端支付接管。官方示例使用正式网关域名，办公端宿主是否支持网页沙箱收银台链接需独立核实。联调时保留订单号和状态用于对账。官方资料已归档到本机 `D:/OmniCart-Agent-runtime/reference/alipay/`。参见 [商家接入办公端智能体](https://aipay.alipay.com/docs/agent-pay/merchant-to-agent-platform.html)、[官方商家 Skill 示例](https://github.com/alipay/ai/tree/main/code_example/page-pay-demo-with-agentpay) 和 [异步通知验签](https://aipay.alipay.com/docs/vibe-pay/ai-web-app-payment-qianyi/api-list/async-notify-verify.html)。

本轮验收分别记录如下。

| 路径 | 已验证 | 待验收 |
| --- | --- | --- |
| 网页对话支付 | 真实模型的购买、规格与查单意图；本地演示入账；桌面与移动浏览器模拟回跳；迁移 `022` 至 `023` | 配置沙箱商户后，由沙箱买家完成一次网页付款与回跳 |
| 办公端 Agent Pay | Windows 官方 `alipay-bot` 0.4.9 可运行，交接命令支持 JSON 输出；Skill 测试覆盖原样传递 `paymentLink` | 在安装官方支付 Skill 的宿主核实沙箱链接能否接管，并验证用户授权与订单结果回传 |

## Agent Pay 生产开通与验收

| 能力 | 开通条件 | 欧米实付验收 |
| --- | --- | --- |
| 网页收银台及办公端 | 商家签约电脑网站支付，配置正式应用和公网 HTTPS 回调。办公端另需支持支付宝支付处理 Skill 的宿主。 | 用同一个商家订单关联收银台、支付宝交易号与欧米入账结果。分别从网页购物车、网页聊天和办公 Agent 发起独立订单。 |
| Android 逐笔支付 | 商家签约 APP 支付，智能体平台获准使用智能体代理支付。 | 验证商家预下单 `prepay_id`、平台签名 `orderStr`、客户端唤起支付宝、用户授权和服务端对账。 |
| 单笔及周期委托 | 企业账号完成委托支付签约，并获得支付宝发放的智能体标识。 | 验证任务授权、查询、撤销、条件触发扣款和对账。覆盖超额度、超次数、过期及撤销后拒绝扣款。 |
| 新终端智能体支付 | 设备厂商、设备型号及 SDK 接入方案通过支付宝定向申请。 | 在已获准的设备上，按该型号支持的交互方式验证用户确认、支付结果回传和订单对账。 |

移动端逐笔和委托支付的官方文档注明暂不支持沙箱调试。网页支付沙箱验收与这些能力的生产验收分别记录。参见 [移动端接入指南](https://aipay.alipay.com/docs/agent-pay/mobile-agent-pay.html)、[委托支付](https://aipay.alipay.com/docs/agent-pay/delegation-pay.html) 和 [新终端智能体支付](https://aipay.alipay.com/products/device-agent-pay)。

## Skill Pay 上架

[欧米到手价比较](../skills/omi-price-compare/SKILL.md) 计算标价、运费和使用期成本，并标记未知费用或未核实的硬性条件。用下列命令从项目根目录生成上传包。

```bash
(cd skills/omi-price-compare && zip -X ../../omi-price-compare.zip SKILL.md scripts/compare_costs.py)
```

团队账号需要在 Skill Pay 签署相关协议，提交技能包并通过安全检测。选择一次性付费模式后，平台交付技能文件。审核通过并取得官方分享入口后，将其填入 `OMNICART_REPORT_SKILLPAY_URL`，网页会显示技能入口。随后用买家环境验证购买、安装和比价结果。参见 [Skill Pay 上架与交付说明](https://skillpay.alipay.com/faq)。

## 外部 Agent 生成报告

将 [欧米选购报告](../skills/omi-report-order/SKILL.md) 安装到支持 Agent Skills 的环境。配置 `OMNICART_REPORT_BASE_URL` 为服务地址，并通过运行环境提供用户已有的 OmniCart Bearer 会话。对 Agent 说“在欧米生成一份 500 元以内的真无线耳机选购报告”。接口直接返回报告和报告编号。

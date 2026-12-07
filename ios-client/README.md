# OmniCart iOS

原生 SwiftUI 客户端，支持 iPhone 和 iPad，最低系统版本为 iOS 17。它与 Web 和 Android 共用 FastAPI、商品目录及 `chat_event_v1`。登录令牌保存在钥匙串中，账户按服务地址隔离。

## 启动

1. 安装完整的 [Xcode](https://developer.apple.com/xcode/) 和 iOS Simulator 运行时。
2. 需要本地联调时，按仓库的[本地启动说明](../README.md#快速开始)启动开发后端。
3. 打开 [OmniCart.xcodeproj](OmniCart.xcodeproj)，选择 `OmniCart` scheme 和 iPhone 模拟器，按 ⌘R。
4. 新安装默认连接 [网页版正式服务](https://123.56.248.67/)。在「我的 → 后端服务」可切换地址并验证。模拟器联调可填 `http://127.0.0.1:8006`，真机联调可填同一局域网内 Mac 的 `.local` 主机名和开发服务端口。
5. 在「欧米」发送「想买 300 元以内的无线耳机，通勤用」，检查流式回复，再点开一张商品卡进入详情。

真机需要在 Xcode 的 Signing & Capabilities 选择自己的开发团队，必要时调整 Bundle Identifier。访问本机开发后端时，将后端绑定到局域网可达的地址，并在 iOS 授权本地网络访问。

## 功能和数据要求

| 入口 | iOS 功能 | 依赖 |
| --- | --- | --- |
| 欧米 | 流式聊天、拍照、相册图片上传、录音转写、商品卡、单品问答、同类对比、历史对话 | 语音实际转写需配置后端 ASR，历史对话需登录与 PostgreSQL |
| 商城 | 商品搜索与分页、详情、规格和数量、加购 | 模拟模式可浏览，登录后可加购 |
| 购物车 | 勾选、改数量、删除、报价核对、打开支付宝网页、查单与取消 | 支付需登录、PostgreSQL 及对应的支付环境。正式收银台在外部打开，回到应用时查单 |
| 我的 | 登录和注册、订单、地址、选购报告、长期偏好、服务地址设置 | 订单、报告和长期偏好需 PostgreSQL |

照片可从系统相册选取，支持相机的设备也可以拍摄。支付使用后端生成的支付宝网页收银台地址。沙箱、演示和正式支付配置见[支付宝接入指南](../docs/PAYATHON.md)。

## macOS 开发检查

Swift Package 复用相同的 SwiftUI 源码和 API 层。以下命令可在只有 Command Line Tools 的 Mac 上构建并运行检查。Mac 构建用于检查共享代码，iOS 构建和设备行为需用 Xcode 验证。

~~~bash
cd ios-client
swift build
swift run OmniCartChecks
~~~

将 `OMNICART_IOS_TEST_URL` 指向本机新启的 Mock 后端，可以额外验收商品目录、流式对话、登录、购物车和地址。可将 `OMNICART_IOS_TEST_IMAGE` 设置为 PNG 路径以覆盖图片上传和图片问答。联调会创建测试账户，请使用独立、空的开发后端。

~~~bash
OMNICART_IOS_TEST_URL=http://127.0.0.1:8006 \
  OMNICART_IOS_TEST_IMAGE=../omi_LOGO/欧米_浅色.png \
  swift run OmniCartChecks
~~~

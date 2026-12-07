import Foundation
import Observation
import Security
#if canImport(OmniCartCore)
import OmniCartCore
#endif

@MainActor @Observable
final class AppState {
    enum Tab: Hashable { case chat, shop, reports, cart, account }

    struct Message: Identifiable {
        let id: String
        var isUser = false
        var text: String = ""
        var image: String?
        var products: [Product] = []
        var actions: [ChatAction] = []
        var card: ShopCard?
        var decisions: [ProductDecision] = []
        var focus: ProductAnalysis?
        var comparison: ProductComparison?
        var clarification: [ClarificationOption] = []
    }

    struct Turn {
        let id = UUID()
        var text: String
        var image: String?
        var mode: String?
        var productID: String?
        var allowComparison: Bool?
        var selectionID: String?
        var selectionOption: String?
        var paymentOrderID: String?
    }

    struct ChatFailure {
        let detail: String
        let canCheckServer: Bool
    }

    struct PaymentLink: Identifiable {
        let id: String
    }

    var tab: Tab = .chat
    var baseURL: URL
    var user: User?
    var notice: String?
    var messages: [Message] = []
    var selectedSKUs: [String: String] = [:]
    var cartRevision = 0
    var paymentLink: PaymentLink?
    var stage = ""
    var requestInProgress = false
    var failedTurn: Turn?
    var chatFailure: ChatFailure?
    private var failedImageData: Data?
    var profileLoading = false
    private var sessionID = UUID().uuidString
    private var conversationID: String?
    private var token: String?
    private var guest: Guest?
    @ObservationIgnored private var chatTask: Task<Void, Never>?
    @ObservationIgnored private var guestTask: Task<Guest, Error>?
    @ObservationIgnored private var backendGeneration = UUID()
    @ObservationIgnored private var transport = URLSession(configuration: .ephemeral)

    init() {
        let stored = UserDefaults.standard.string(forKey: "omnicart.ios.backend")
        baseURL = stored.flatMap { try? OmniCartAPI.serverURL($0) } ?? OmniCartAPI.webServerURL
        token = SessionKeychain.read(baseURL)
    }

    var api: OmniCartAPI {
        OmniCartAPI(baseURL: baseURL, token: token, guestToken: token == nil ? guest?.guestToken : nil, session: transport)
    }

    func present(_ error: Error) {
        if !(error is CancellationError) { notice = error.localizedDescription }
    }

    func setServer(_ input: String) async throws {
        let url = try OmniCartAPI.serverURL(input)
        let probeSession = URLSession(configuration: .ephemeral)
        defer { probeSession.finishTasksAndInvalidate() }
        let probe = OmniCartAPI(baseURL: url, session: probeSession)
        let _: Health = try await probe.request(["api", "health"])
        UserDefaults.standard.set(url.absoluteString, forKey: "omnicart.ios.backend")
        guard baseURL != url else { return }
        backendGeneration = UUID()
        transport.invalidateAndCancel()
        transport = URLSession(configuration: .ephemeral)
        guestTask?.cancel()
        guestTask = nil
        guest = nil
        user = nil
        profileLoading = false
        paymentLink = nil
        baseURL = url
        token = SessionKeychain.read(url)
        resetChat()
        cartRevision += 1
        await restore()
    }

    func restore() async {
        guard token != nil else { return }
        let generation = backendGeneration
        let currentToken = token
        profileLoading = true
        defer { if backendGeneration == generation { profileLoading = false } }
        do {
            let profile: User = try await api.request(["api", "auth", "profile"])
            guard backendGeneration == generation, token == currentToken else { return }
            user = profile
        } catch APIError.status(401, _) {
            guard backendGeneration == generation, token == currentToken else { return }
            token = nil
            SessionKeychain.remove(baseURL)
        } catch {
            if backendGeneration == generation { present(error) }
        }
    }

    func authorizedAPI() async throws -> OmniCartAPI {
        if token != nil { return api }
        if let guest, guest.expiresAt > Date().timeIntervalSince1970 + 30 { return api }
        let generation = backendGeneration
        let task: Task<Guest, Error>
        if let guestTask {
            task = guestTask
        } else {
            let client = OmniCartAPI(baseURL: baseURL, session: transport)
            task = Task { try await client.request(["api", "auth", "guest"], method: "POST") }
            guestTask = task
        }
        defer { if backendGeneration == generation { guestTask = nil } }
        let identity = try await task.value
        guard generation == backendGeneration else { throw CancellationError() }
        if token == nil { guest = identity }
        return api
    }

    func authenticate(username: String, password: String, register: Bool, email: String = "", phone: String = "") async throws {
        let generation = backendGeneration
        let currentAPI = try await authorizedAPI()
        let endpoint = register ? "register" : "login"
        var credentials = ["username": username.trimmingCharacters(in: .whitespacesAndNewlines), "password": password]
        if register {
            credentials["email"] = email.trimmingCharacters(in: .whitespacesAndNewlines)
            credentials["phone"] = phone.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let result: User = try await currentAPI.request(
            ["api", "auth", endpoint], method: "POST",
            body: credentials
        )
        guard generation == backendGeneration else { throw CancellationError() }
        guard let loginToken = result.token, !loginToken.isEmpty else {
            throw APIError.server("登录响应缺少会话。")
        }
        let saved = SessionKeychain.write(loginToken, for: baseURL)
        token = loginToken
        user = result
        guest = nil
        resetChat()
        cartRevision += 1
        if !saved { notice = "本次会话已登录，系统钥匙串暂时无法保存登录状态。" }
    }

    func logout() async throws {
        let generation = backendGeneration
        do {
            let _: Guest = try await api.request(["api", "auth", "logout"], method: "POST")
        } catch APIError.status(401, _) {
            // The server no longer recognizes this session.
        }
        guard generation == backendGeneration else { throw CancellationError() }
        token = nil
        user = nil
        guest = nil
        paymentLink = nil
        SessionKeychain.remove(baseURL)
        resetChat()
        cartRevision += 1
    }

    func resetChat() {
        chatTask?.cancel()
        chatTask = nil
        requestInProgress = false
        stage = ""
        messages = []
        selectedSKUs = [:]
        failedTurn = nil
        chatFailure = nil
        failedImageData = nil
        conversationID = nil
        sessionID = UUID().uuidString
    }

    func load(_ conversation: Conversation) async throws {
        let generation = backendGeneration
        let history: ChatHistory = try await api.request(["api", "conversations", conversation.id, "messages"])
        guard generation == backendGeneration, user != nil else { throw CancellationError() }
        resetChat()
        conversationID = conversation.id
        sessionID = conversation.sessionId
        messages = history.messages.map { message in
            if let update = message.metadata.selectionUpdate, let id = update.selectionId, let sku = update.skuId {
                selectedSKUs[id] = sku
            }
            return Message(id: message.id, isUser: message.role == "user", text: message.content,
                           image: message.imageUrl, products: message.productRefs.compactMap { history.products[$0] },
                           actions: message.metadata.actions ?? [], card: message.metadata.shopCard,
                           decisions: message.metadata.decisionResults ?? [], focus: message.metadata.focusAnalysis,
                           comparison: message.metadata.comparison, clarification: message.metadata.clarificationOptions ?? [])
        }
    }

    func deleteConversation(_ conversation: Conversation) async throws {
        let generation = backendGeneration
        let response: Acknowledgement = try await api.request(["api", "conversations", conversation.id], method: "DELETE")
        guard response.ok else { throw APIError.server("删除对话失败，请重试。") }
        guard generation == backendGeneration else { throw CancellationError() }
        if conversationID == conversation.id { resetChat() }
    }

    func send(_ turn: Turn, imageData: Data? = nil, retry: Bool = false) {
        guard !requestInProgress else { return }
        failedTurn = nil
        chatFailure = nil
        failedImageData = nil
        stage = imageData == nil ? "正在连接欧米" : "正在上传图片"
        requestInProgress = true
        let userMessage = Message(id: turn.id.uuidString, isUser: true, text: turn.text, image: turn.image)
        let replyID = "reply-\(turn.id.uuidString)"
        if !retry { messages.append(userMessage) }
        messages.removeAll { $0.id == replyID }
        messages.append(Message(id: replyID))
        chatTask = Task {
            var requestTurn = turn
            var deliveredResult = false
            defer {
                if !Task.isCancelled {
                    requestInProgress = false
                    stage = ""
                    chatTask = nil
                }
            }
            do {
                let client = try await authorizedAPI()
                if let imageData {
                    let image: Upload = try await client.upload(
                        ["api", "upload"], field: "file", filename: "photo.jpg",
                        mimeType: "image/jpeg", data: imageData
                    )
                    try Task.checkCancellation()
                    requestTurn.image = image.imageUrl
                    if let index = messages.firstIndex(where: { $0.id == userMessage.id }) {
                        messages[index].image = image.imageUrl
                    }
                }
                var body: [String: Any] = [
                    "message": requestTurn.text, "turn_id": requestTurn.id.uuidString,
                    "session_id": sessionID, "cart_payment": true
                ]
                body["conversation_id"] = conversationID
                body["user_id"] = user?.userId
                body["image_url"] = requestTurn.image
                body["mode"] = requestTurn.mode
                body["target_product_id"] = requestTurn.productID
                body["allow_same_category_comparison"] = requestTurn.allowComparison
                body["selection_id"] = requestTurn.selectionID
                body["selection_option"] = requestTurn.selectionOption
                if let paymentOrderID = requestTurn.paymentOrderID {
                    body["payment_order_id"] = paymentOrderID
                    body["check_payment_order"] = true
                }

                try await client.stream(body) { event in
                    guard !Task.isCancelled,
                          let index = messages.firstIndex(where: { $0.id == replyID }) else { return }
                    switch event {
                    case .stage(let text): stage = text
                    case .token(let text): messages[index].text += text
                    case .cartChanged: cartRevision += 1
                    case .result(let result):
                        deliveredResult = true
                        conversationID = result.conversationId.flatMap { $0.isEmpty ? nil : $0 } ?? conversationID
                        messages[index] = Message(id: replyID, text: result.answer, products: result.products ?? [],
                                                  actions: result.actions ?? [], card: result.shopCard,
                                                  decisions: result.decisionResults ?? [], focus: result.focusAnalysis,
                                                  comparison: result.comparison, clarification: result.clarificationOptions ?? [])
                        if let update = result.selectionUpdate, let id = update.selectionId, let sku = update.skuId {
                            selectedSKUs[id] = sku
                        }
                        cartRevision += 1
                    }
                }
            } catch {
                guard !Task.isCancelled else { return }
                if deliveredResult {
                    if !(error is URLError) { present(error) }
                    return
                }
                failedTurn = requestTurn
                failedImageData = requestTurn.image == nil ? imageData : nil
                chatFailure = describeChatFailure(error)
                messages.removeAll { $0.id == replyID && $0.text.isEmpty }
            }
        }
    }

    func retryChat() {
        guard let failedTurn else { return }
        send(failedTurn, imageData: failedImageData, retry: true)
    }

    private func describeChatFailure(_ error: Error) -> ChatFailure {
        if let networkError = error as? URLError,
           [.cannotConnectToHost, .cannotFindHost, .dnsLookupFailed, .notConnectedToInternet,
            .networkConnectionLost, .timedOut].contains(networkError.code) {
            return ChatFailure(detail: "连接不到欧米服务。请检查网络和「我的」中的后端服务地址。", canCheckServer: true)
        }
        return ChatFailure(detail: error.localizedDescription, canCheckServer: false)
    }

    func stopChat() {
        chatTask?.cancel()
        chatTask = nil
        requestInProgress = false
        stage = ""
        messages.removeAll { !$0.isUser && $0.text.isEmpty && $0.card == nil && $0.products.isEmpty }
    }

    func ask(productID: String, title: String, compare: Bool = false) {
        tab = .chat
        send(Turn(text: compare ? "请把「\(title)」与同类商品横向对比，说明主要差异、分别适合谁，以及我该怎么选。" : "帮我分析一下「\(title)」",
                  mode: compare ? "same_category_comparison" : "product_focused_analysis",
                  productID: productID, allowComparison: compare))
    }

    func choose(_ option: ShopCard.Option, from card: ShopCard) {
        guard let id = card.payload.selectionId, let key = option.selectionOption, selectedSKUs[id] == nil else { return }
        send(Turn(text: "选购规格：\(option.label)", selectionID: id, selectionOption: key))
    }

    func openPayment(_ id: String) {
        paymentLink = PaymentLink(id: id)
    }

    func confirmShoppingAction(_ confirmation: String) async throws {
        let generation = backendGeneration
        let response: ShoppingConfirmation = try await api.request(
            ["api", "recommend", "confirm-shop-action"], method: "POST", body: ["confirmation": confirmation]
        )
        guard generation == backendGeneration else { throw CancellationError() }
        guard response.ok else { throw APIError.server(response.message ?? "此操作未完成。") }
        cartRevision += 1
        notice = response.message ?? "操作已完成。"
    }

    func editCartItem(_ id: String, quantity: Int? = nil, selected: Bool? = nil, remove: Bool = false) async throws {
        let generation = backendGeneration
        let path = ["api", "cart", "items", id]
        if remove {
            let result: Acknowledgement = try await api.request(path, method: "DELETE")
            guard result.ok else { throw APIError.server("这件商品已经移除，请刷新购物车。") }
        } else {
            var body: [String: Any] = [:]
            body["quantity"] = quantity
            body["selected"] = selected
            let _: Cart.Item = try await api.request(path, method: "PUT", body: body)
        }
        guard generation == backendGeneration else { throw CancellationError() }
        cartRevision += 1
    }

    func add(_ product: Product, sku: String?, quantity: Int) async throws {
        try await add(productID: product.id, sku: sku, quantity: quantity)
    }

    func add(productID: String, sku: String?, quantity: Int, selectionID: String? = nil) async throws {
        guard let user else { throw APIError.server("登录后可以加入购物车。") }
        let generation = backendGeneration
        let client = api
        var body: [String: Any] = ["product_id": productID, "quantity": quantity]
        body["sku_id"] = sku as Any? ?? NSNull()
        var context: [URLQueryItem] = [
            .init(name: "user_id", value: user.userId), .init(name: "session_id", value: sessionID),
            .init(name: "conversation_id", value: conversationID ?? "")
        ]
        if let selectionID { context.append(.init(name: "selection_id", value: selectionID)) }
        let _: Cart.Item = try await client.request(["api", "cart", "items"], method: "POST", body: body, query: context)
        guard generation == backendGeneration, self.user?.userId == user.userId else { throw CancellationError() }
        cartRevision += 1
        notice = "已加入购物车"
    }

    private struct Health: Decodable { let status: String }
    private struct ShoppingConfirmation: Decodable { let ok: Bool; let message: String? }
    private struct Upload: Decodable { let imageUrl: String }
}

struct Acknowledgement: Decodable { let ok: Bool }

private enum SessionKeychain {
    static func attributes(_ url: URL) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: "com.omnicart.ios.session", kSecAttrAccount as String: url.absoluteString]
    }

    static func read(_ url: URL) -> String? {
        var query = attributes(url)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func remove(_ url: URL) {
        SecItemDelete(attributes(url) as CFDictionary)
    }

    static func write(_ token: String, for url: URL) -> Bool {
        let query = attributes(url)
        let data = Data(token.utf8)
        let status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecSuccess { return true }
        guard status == errSecItemNotFound else { return false }
        var entry = query
        entry[kSecValueData as String] = data
        entry[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        return SecItemAdd(entry as CFDictionary, nil) == errSecSuccess
    }
}

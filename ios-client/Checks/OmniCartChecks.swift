import Darwin
import Foundation
import OmniCartCore

@main
enum OmniCartChecks {
    static func main() async {
        do {
            try serverAddress()
            try await streamedCards()
            try await productSummary()
            print("PASS: server URL policy, checkout cards, and product summary stream")
            if let base = ProcessInfo.processInfo.environment["OMNICART_IOS_TEST_URL"] {
                try await mockBackend(base)
                print("PASS: mock backend catalog, streamed recommendation, account, cart and addresses")
                if ProcessInfo.processInfo.environment["OMNICART_IOS_TEST_IMAGE"] != nil {
                    print("PASS: mock backend image upload and image chat")
                }
            }
        } catch {
            FileHandle.standardError.write(Data("FAIL: \(error.localizedDescription)\n".utf8))
            exit(EXIT_FAILURE)
        }
    }

    private static func serverAddress() throws {
        try check(try OmniCartAPI.serverURL("http://127.0.0.1:8006").absoluteString == "http://127.0.0.1:8006/")
        try check((try? OmniCartAPI.serverURL("http://devmac.local:8006")) != nil)
        try check((try? OmniCartAPI.serverURL("https://shop.example.com")) != nil)
        try check((try? OmniCartAPI.serverURL("http://shop.example.com")) == nil)
        try check((try? OmniCartAPI.serverURL("https://user:secret@shop.example.com/")) == nil)
        try check((try? OmniCartAPI.serverURL("https://shop.example.com/api")) == nil)
        try check(OmniCartAPI.alipayCheckoutURL(URL(string: "https://openapi.alipay.com/gateway.do?trade=1")) != nil)
        try check(OmniCartAPI.alipayCheckoutURL(URL(string: "https://openapi.alipay.com.example.com/gateway.do")) == nil)
        try check(OmniCartAPI.alipayCheckoutURL(URL(string: "https://openapi.alipay.com:444/gateway.do")) == nil)
    }

    private static func streamedCards() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [FixtureStream.self]
        let client = OmniCartAPI(baseURL: try OmniCartAPI.serverURL("https://shop.example.com"),
                                 session: URLSession(configuration: configuration))
        var result: ChatResult?
        var status: [String] = []
        var tokens: [String] = []
        try await client.stream(["message": "这件商品"]) { event in
            switch event {
            case .stage(let text): status.append(text)
            case .token(let text): tokens.append(text)
            case .result(let value): result = value
            case .cartChanged: break
            }
        }
        try check(status == ["正在核对"])
        try check(tokens == ["核对", "商品"])
        try check(result?.answer == tokens.joined())
        try check(result?.shopCard?.payload.selectionId == "aabb")
        try check(result?.shopCard?.payload.skus?.first?.selectionOption == "b1")
        try check(result?.actions?.first?.paymentOrder == "ab12")

        let expected: [(String, (ShopCard.Payload) -> Bool)] = [
            ("cart_summary", { $0.items?.first?.cartItemId == "cart-1" && $0.items?.first?.skus?.first?.price == 99 && $0.count == 2 }),
            ("order_preview", { $0.items?.first?.quantity == 2 && $0.address?.formatted == "上海市测试路" && $0.total == 198 }),
            ("order_created", { $0.orderId == "order-1" && $0.eta == "明天送达" }),
            ("product_payment", { $0.item?.title == "耳机" && $0.amountFen == 19800 && $0.mode == "demo" })
        ]
        for (kind, validate) in expected {
            var card: ShopCard?
            let host = kind.replacingOccurrences(of: "_", with: "-")
            let fixture = OmniCartAPI(baseURL: try OmniCartAPI.serverURL("https://\(host).example.com"),
                                      session: URLSession(configuration: configuration))
            try await fixture.stream(["message": kind]) { event in
                if case let .result(result) = event { card = result.shopCard }
            }
            guard let card else { throw CheckFailure(message: "Missing \(kind) card") }
            try check(card.kind == kind && validate(card.payload))
        }
    }

    private static func productSummary() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [FixtureStream.self]
        let client = OmniCartAPI(baseURL: try OmniCartAPI.serverURL("https://shop.example.com"),
                                 session: URLSession(configuration: configuration))
        var chunks: [String] = []
        try await client.streamProductSummary("p1", query: "通勤") { chunks.append($0) }
        try check(chunks == ["适合", "通勤"])
    }

    private static func mockBackend(_ base: String) async throws {
        let url = try OmniCartAPI.serverURL(base)
        var client = OmniCartAPI(baseURL: url, session: URLSession(configuration: .ephemeral))
        let guest: Guest = try await client.request(["api", "auth", "guest"], method: "POST")
        try check(guest.expiresAt > Date().timeIntervalSince1970)
        client.guestToken = guest.guestToken

        let catalog: CatalogPage = try await client.request(["api", "products"], query: [
            .init(name: "page_size", value: "3")
        ])
        try check(catalog.total > 0 && catalog.items.count == 3)
        guard let entry = catalog.items.first else { throw CheckFailure(message: "Missing product") }
        let product: Product = try await client.request(["api", "products", entry.id])
        try check(product.id == entry.id)

        var tokens = ""
        var result: ChatResult?
        try await client.stream([
            "message": "想买 300 元以内的无线耳机，通勤用",
            "session_id": UUID().uuidString, "turn_id": UUID().uuidString, "cart_payment": true
        ]) { event in
            switch event {
            case .token(let text): tokens += text
            case .result(let value): result = value
            default: break
            }
        }
        try check(tokens == result?.answer && !tokens.isEmpty && result?.products?.isEmpty == false)

        if let path = ProcessInfo.processInfo.environment["OMNICART_IOS_TEST_IMAGE"] {
            let data = try Data(contentsOf: URL(fileURLWithPath: path))
            let upload: Upload = try await client.upload(
                ["api", "upload"], field: "file", filename: "fixture.png", mimeType: "image/png", data: data
            )
            try check(upload.imageUrl.hasPrefix("/api/uploads/"))
            var recognized = false
            try await client.stream([
                "message": "看看这张图片", "image_url": upload.imageUrl, "session_id": UUID().uuidString,
                "turn_id": UUID().uuidString
            ]) { if case .result(let answer) = $0 { recognized = !answer.answer.isEmpty } }
            try check(recognized)
        }

        do {
            let _: Cart = try await client.request(["api", "cart"])
            throw CheckFailure(message: "The guest unexpectedly accessed the authenticated cart")
        } catch APIError.status(401, _) {}

        let username = "ios_" + UUID().uuidString.prefix(10)
        let password = UUID().uuidString + "Aa9"
        let credentials = ["username": String(username), "password": password]
        let created: User = try await client.request(["api", "auth", "register"], method: "POST", body: credentials)
        try check(created.token?.isEmpty == false)
        let signedIn: User = try await client.request(["api", "auth", "login"], method: "POST", body: credentials)
        client.token = signedIn.token
        client.guestToken = nil
        let profile: User = try await client.request(["api", "auth", "profile"])
        try check(profile.userId == created.userId && profile.username == username)
        var body: [String: Any] = ["product_id": product.id, "quantity": 1]
        body["sku_id"] = product.skus?.first?.id
        let added: Cart.Item = try await client.request(["api", "cart", "items"], method: "POST", body: body)
        let updated: Cart.Item = try await client.request(
            ["api", "cart", "items", added.id], method: "PUT", body: ["quantity": 2, "selected": false]
        )
        try check(updated.quantity == 2 && !updated.selected)
        let cart: Cart = try await client.request(["api", "cart"])
        try check(cart.items.first?.id == added.id)
        let removed: Acknowledgement = try await client.request(["api", "cart", "items", added.id], method: "DELETE")
        try check(removed.ok)
        let empty: Cart = try await client.request(["api", "cart"])
        try check(empty.items.isEmpty)

        let address: Address = try await client.request(["api", "addresses"], method: "POST", body: [
            "name": "测试用户", "phone": "10000000000", "city": "上海市", "detail": "测试地址", "is_default": true
        ])
        let addresses: Addresses = try await client.request(["api", "addresses"])
        try check(addresses.addresses.first?.id == address.id)
        let _: Guest = try await client.request(["api", "auth", "logout"], method: "POST")
        do {
            let _: User = try await client.request(["api", "auth", "profile"])
            throw CheckFailure(message: "Profile remained accessible after logout")
        } catch APIError.status(401, _) {
            // Revocation is checked by the existing authentication endpoint.
        }
    }

    private static func check(_ value: @autoclosure () throws -> Bool, line: UInt = #line) throws {
        guard try value() else { throw CheckFailure(message: "Check failed on line \(line)") }
    }

    private struct CheckFailure: LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    private struct Acknowledgement: Decodable { let ok: Bool }
    private struct Addresses: Decodable { let addresses: [Address] }
    private struct Upload: Decodable { let imageUrl: String }
}

private final class FixtureStream: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let response = HTTPURLResponse(
            url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "text/event-stream"]
        ) else { return }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        let frames: [String]
        if url.path == "/api/products/p1/ai-summary" {
            frames = [": heartbeat", "", "data: {\"text\":\"适合\"}", "", "data: {\"text\":\"通勤\"}", "", "event: done", "data: {}", "", ""]
        } else if let kind = url.host?.split(separator: ".").first?.replacingOccurrences(of: "-", with: "_"),
                  let payload = Self.checkoutPayloads[kind] {
            frames = ["event: result", "data: {\"answer\":\"核对商品\",\"shop_card\":{\"kind\":\"\(kind)\",\"payload\":\(payload)}}", "", "event: done", "data: {}", "", ""]
        } else {
            frames = [
            ": heartbeat", "", "event: stage", "data: {\"text\":\"正在核对\"}", "", "event: token",
            "data: {\"text\":\"核对\"}", "", "event: token", "data: {\"text\":\"商品\"}", "", "event: result",
            "data: {\"answer\":\"核对商品\",", "data: \"shop_card\":{\"kind\":\"sku_picker\",\"payload\":{",
            "data: \"selection_id\":\"aabb\",\"skus\":[{\"sku_id\":\"blue\",\"label\":\"蓝色\",\"selection_option\":\"b1\"}]}},",
            "data: \"actions\":[{\"type\":\"quick_reply\",\"route\":\"cart?payment=ab12\"}]}", "",
            "event: done", "data: {\"finish_reason\":\"stop\"}", "", ""
            ]
        }
        let bytes = Data(frames.joined(separator: "\r\n").utf8)
        for offset in stride(from: 0, to: bytes.count, by: 17) {
            client?.urlProtocol(self, didLoad: bytes.subdata(in: offset..<min(offset + 17, bytes.count)))
        }
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}

    private static let checkoutPayloads = [
        "cart_summary": #"{"items":[{"cart_item_id":"cart-1","title":"耳机","price":99,"quantity":2,"skus":[{"sku_id":"blue","properties":{"色":"蓝"},"price":99}]}],"count":2,"total":198}"#,
        "order_preview": #"{"items":[{"title":"耳机","price":99,"quantity":2}],"has_address":true,"address":{"city":"上海市","detail":"测试路"},"total":198}"#,
        "order_created": #"{"order_id":"order-1","items":[{"title":"耳机","price":99,"quantity":2}],"total":198,"eta":"明天送达"}"#,
        "product_payment": #"{"order_id":"order-1","item":{"title":"耳机","price":99,"quantity":2},"amount_fen":19800,"mode":"demo"}"#
    ]
}

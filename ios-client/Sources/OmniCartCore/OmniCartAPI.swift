import Foundation

public enum APIError: LocalizedError {
    case invalidServer
    case status(Int, String)
    case server(String)
    case incompleteStream

    public var errorDescription: String? {
        switch self {
        case .invalidServer: return "请输入 HTTPS 服务地址或本机 HTTP 开发地址。"
        case .status(_, let message), .server(let message): return message
        case .incompleteStream: return "连接结束前未收到完整回复，可以重试此轮对话。"
        }
    }
}

public struct OmniCartAPI {
    public static let webServerURL = URL(string: "https://123.56.248.67/")!

    public let baseURL: URL
    public var token: String?
    public var guestToken: String?
    private let session: URLSession

    public init(baseURL: URL, token: String? = nil, guestToken: String? = nil, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.token = token
        self.guestToken = guestToken
        self.session = session
    }

    public static func serverURL(_ value: String) throws -> URL {
        let value = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: value),
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/" else { throw APIError.invalidServer }
        let local = ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host.lowercased())
            || host.lowercased().hasSuffix(".local")
        guard parts.scheme == "https" || (parts.scheme == "http" && local) else { throw APIError.invalidServer }
        parts.path = "/"
        guard let url = parts.url else { throw APIError.invalidServer }
        return url
    }

    public func assetURL(_ ref: String?) -> URL? {
        guard let ref, !ref.isEmpty, let url = URL(string: ref, relativeTo: baseURL)?.absoluteURL,
              ["https", "http"].contains(url.scheme ?? "") else { return nil }
        return url
    }

    public func request<T: Decodable>(
        _ path: [String], method: String = "GET", body: [String: Any]? = nil,
        query: [URLQueryItem] = []
    ) async throws -> T {
        let request = try makeRequest(path, method: method, body: body, query: query)
        let (data, response) = try await session.data(for: request)
        try validate(response, data: data)
        if let error = (try? Self.decode(ErrorPayload.self, data))?.error {
            throw APIError.server(error)
        }
        return try Self.decode(T.self, data)
    }

    public func upload<T: Decodable>(
        _ path: [String], field: String, filename: String, mimeType: String, data: Data
    ) async throws -> T {
        let boundary = UUID().uuidString
        var request = try makeRequest(path, method: "POST")
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        var body = Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(field)\"; filename=\"\(filename)\"\r\nContent-Type: \(mimeType)\r\n\r\n".utf8)
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        let (payload, response) = try await session.upload(for: request, from: body)
        try validate(response, data: payload)
        return try Self.decode(T.self, payload)
    }

    public func speechAudio(for text: String) async throws -> Data {
        let request = try makeRequest(["api", "voice", "tts"], method: "POST", body: ["text": text, "voice": "Cherry"])
        let (data, response) = try await session.data(for: request)
        try validate(response, data: data)
        guard response.mimeType == "audio/wav", data.count >= 100 else {
            throw APIError.server("欧米暂时无法朗读这条回复。")
        }
        return data
    }

    public func stream(_ body: [String: Any], onEvent: (ChatEvent) -> Void) async throws {
        var hasResult = false
        try await readEvents(["api", "recommend", "stream"], body: body) { frame in
            let data = Data(frame.data.utf8)
            switch frame.name {
            case "stage":
                if let text = (try? Self.decode(TextPayload.self, data))?.text { onEvent(.stage(text)) }
            case "token":
                let text = (try? Self.decode(TextPayload.self, data))?.text ?? frame.data
                onEvent(.token(text))
            case "cart_changed": onEvent(.cartChanged)
            case "result":
                onEvent(.result(try Self.decode(ChatResult.self, data)))
                hasResult = true
            default: break
            }
        }
        guard hasResult else { throw APIError.incompleteStream }
    }

    public func streamProductSummary(_ productID: String, query: String, onText: (String) -> Void) async throws {
        var hasText = false
        try await readEvents(["api", "products", productID, "ai-summary"], body: ["query": query]) { frame in
            if let text = (try? Self.decode(TextPayload.self, Data(frame.data.utf8)))?.text, !text.isEmpty {
                hasText = true
                onText(text)
            }
        }
        guard hasText else { throw APIError.server("暂时无法生成商品摘要。") }
    }

    public static func alipayCheckoutURL(_ url: URL?) -> URL? {
        guard let url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme == "https", parts.port == nil || parts.port == 443,
              parts.user == nil, parts.password == nil, parts.percentEncodedPath == "/gateway.do",
              ["openapi.alipay.com", "openapi-sandbox.dl.alipaydev.com"].contains(parts.host?.lowercased() ?? "") else { return nil }
        return url
    }

    private func readEvents(_ path: [String], body: [String: Any], onFrame: (EventStream.Frame) throws -> Void) async throws {
        var request = try makeRequest(path, method: "POST", body: body)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        let (bytes, response) = try await session.bytes(for: request)
        if let response = response as? HTTPURLResponse, !(200..<300).contains(response.statusCode) {
            var data = Data()
            for try await byte in bytes {
                data.append(byte)
                if data.count >= 8192 { break }
            }
            try validate(response, data: data)
        }
        guard let response = response as? HTTPURLResponse, response.mimeType == "text/event-stream" else {
            throw APIError.server("服务未返回事件流。")
        }

        var parser = EventStream()
        var finished = false
        func dispatch(_ frame: EventStream.Frame) throws {
            if frame.name == "error" || frame.name == "done" {
                let payload = try? Self.decode(TextPayload.self, Data(frame.data.utf8))
                if frame.name == "error" || payload?.finishReason == "error" {
                    throw APIError.server(payload?.message ?? "请求未完成，请重试。")
                }
                finished = true
                return
            }
            try onFrame(frame)
        }

        // Read byte-delimited lines so blank lines remain SSE frame boundaries.
        var line = Data()
        for try await byte in bytes {
            if byte == 10 {
                if line.last == 13 { line.removeLast() }
                if let frame = parser.read(String(decoding: line, as: UTF8.self)) { try dispatch(frame) }
                line.removeAll(keepingCapacity: true)
                if finished { break }
            } else {
                line.append(byte)
            }
        }
        if !finished {
            if !line.isEmpty, let frame = parser.read(String(decoding: line, as: UTF8.self)) { try dispatch(frame) }
            if let frame = parser.finish() { try dispatch(frame) }
        }
        try Task.checkCancellation()
    }

    private func makeRequest(
        _ path: [String], method: String, body: [String: Any]? = nil, query: [URLQueryItem] = []
    ) throws -> URLRequest {
        var parts = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/%")
        let encoded = path.compactMap { $0.addingPercentEncoding(withAllowedCharacters: allowed) }
        guard encoded.count == path.count, !path.contains("."), !path.contains("..") else { throw APIError.invalidServer }
        parts?.percentEncodedPath = "/" + encoded.joined(separator: "/")
        if !query.isEmpty { parts?.queryItems = query }
        guard let url = parts?.url else { throw APIError.invalidServer }
        var request = URLRequest(url: url, timeoutInterval: 120)
        request.httpMethod = method
        if let token { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let guestToken { request.setValue(guestToken, forHTTPHeaderField: "X-Guest-Token") }
        if let body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    private func validate(_ response: URLResponse, data: Data) throws {
        guard let response = response as? HTTPURLResponse else { throw APIError.server("服务响应无效。") }
        guard (200..<300).contains(response.statusCode) else {
            let detail = (try? Self.decode(ErrorPayload.self, data))?.detail
            throw APIError.status(response.statusCode, detail ?? "服务请求失败（\(response.statusCode)）。")
        }
    }

    static func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(type, from: data)
    }

    private struct ErrorPayload: Decodable {
        let detail: String?
        let error: String?

        enum CodingKeys: String, CodingKey { case detail, error }

        init(from decoder: Decoder) throws {
            let data = try decoder.container(keyedBy: CodingKeys.self)
            detail = try? data.decode(String.self, forKey: .detail)
            error = try? data.decode(String.self, forKey: .error)
        }
    }

    private struct TextPayload: Decodable {
        let text: String?
        let message: String?
        let finishReason: String?
    }
}

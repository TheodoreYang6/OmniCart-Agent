import Foundation

public struct User: Decodable {
    public let userId: String
    public let username: String
    public let token: String?
}

public struct Guest: Decodable {
    public let guestToken: String
    public let expiresAt: TimeInterval
}

public struct Product: Decodable, Identifiable {
    public var id: String { productId }
    public let productId: String
    public let title: String
    public let brand: String?
    public let category: String?
    public let subCategory: String?
    public let price: Double?
    public let imageUrls: [String]?
    public let skus: [SKU]?
    public let marketingDescription: String?
    public let officialFaq: [FAQ]?
    public let userReviews: [Review]?
    public let recommendationReason: String?

    public struct SKU: Decodable, Identifiable {
        public var id: String { skuId }
        public let skuId: String
        public let price: Double
        public let properties: [String: String]?

        public var label: String {
            let values = (properties ?? [:]).sorted { $0.key < $1.key }.map { "\($0.key) · \($0.value)" }
            return values.isEmpty ? skuId : values.joined(separator: " / ")
        }
    }

    public struct FAQ: Decodable, Hashable {
        public let question: String
        public let answer: String
    }

    public struct Review: Decodable, Hashable {
        public let nickname: String
        public let rating: Double
        public let content: String
    }
}

public struct CatalogPage: Decodable {
    public let total: Int
    public let items: [Product]
}

public struct Cart: Decodable {
    public let items: [Item]
    public let totalPrice: Double

    public struct Item: Decodable, Identifiable {
        public var id: String { cartItemId }
        public let cartItemId: String
        public let productId: String
        public let title: String
        public let skuLabel: String?
        public let quantity: Int
        public let selected: Bool
        public let price: Double
        public let imageUrl: String?
    }
}

public struct CartPayment: Decodable, Identifiable {
    public var id: String { orderId }
    public let orderId: String
    public let status: String
    public let amountFen: Int
    public let mode: String
    public let expired: Bool
    public let cancelRequested: Bool
    public let checkoutUrl: URL?
    public let directPurchase: Bool?
    public let tradeNo: String?
    public let address: Address?
    public let items: [LineItem]

    public struct Cancellation: Decodable, Identifiable {
        public var id: String { orderId }
        public let orderId: String
        public let firstItemTitle: String
        public let amountFen: Int
    }

    public struct Service: Decodable {
        public let enabled: Bool
        public let canViewOrders: Bool
    }
}

public struct LineItem: Decodable {
    public let title: String
    public let price: Double
    public let quantity: Int
    public let skuLabel: String?
}

public struct Address: Decodable, Identifiable {
    public var id: String { addressId ?? formatted }
    public let addressId: String?
    public let name: String?
    public let phone: String?
    public let province: String?
    public let city: String?
    public let district: String?
    public let detail: String?
    public let isDefault: Bool?

    public var formatted: String {
        [province, city, district, detail].compactMap { $0 }.joined()
    }
}

public struct Order: Decodable, Identifiable {
    public var id: String { orderId }
    public let orderId: String
    public let status: String
    public let totalPrice: Double
    public let createdAt: String?
    public let items: [LineItem]
}

public struct Conversation: Decodable, Identifiable {
    public var id: String { conversationId }
    public let conversationId: String
    public let sessionId: String
    public let title: String?
    public let lastMessage: String?
}

public struct ChatHistory: Decodable {
    public let messages: [Message]
    public let products: [String: Product]

    public struct Message: Decodable, Identifiable {
        public var id: String { messageId }
        public let messageId: String
        public let role: String
        public let content: String
        public let imageUrl: String?
        public let productRefs: [String]
        public let metadata: Metadata
    }

    public struct Metadata: Decodable {
        public let actions: [ChatAction]?
        public let shopCard: ShopCard?
        public let selectionUpdate: SelectionUpdate?
        public let decisionResults: [ProductDecision]?
        public let focusAnalysis: ProductAnalysis?
        public let comparison: ProductComparison?
        public let clarificationOptions: [ClarificationOption]?
    }
}

public struct ChatResult: Decodable {
    public let answer: String
    public let products: [Product]?
    public let conversationId: String?
    public let messageId: String?
    public let actions: [ChatAction]?
    public let shopCard: ShopCard?
    public let selectionUpdate: SelectionUpdate?
    public let requiresLogin: Bool?
    public let decisionResults: [ProductDecision]?
    public let focusAnalysis: ProductAnalysis?
    public let comparison: ProductComparison?
    public let clarificationOptions: [ClarificationOption]?
}

public struct ClarificationOption: Decodable {
    public let label: String?
    public let value: String?
}

public struct ProductDecision: Decodable {
    public let productId: String
    public let recommendationReason: String?
    public let positiveSignal: String?
    public let riskFactors: [String]?
}

public struct ProductAnalysis: Decodable, Identifiable {
    public var id: String { productId }
    public let productId: String
    public let title: String
    public let price: Double?
    public let imageUrl: String?
    public let attributes: [String: String]?
    public let highlights: [String]?
    public let cautions: [String]?
    public let suitableFor: String?
}

public struct ProductComparison: Decodable {
    public let dimensions: [String]
    public let target: ProductAnalysis
    public let alternatives: [ProductAnalysis]
    public let verdict: Verdict

    public struct Verdict: Decodable {
        public let text: String
        public let reasons: [String]
    }
}

public struct SelectionUpdate: Decodable {
    public let selectionId: String?
    public let skuId: String?
}

public struct ShopCard: Decodable {
    public let kind: String
    public let payload: Payload

    public struct Payload: Decodable {
        public let title: String?
        public let orderId: String?
        public let amountFen: Int?
        public let selectionId: String?
        public let skus: [Option]?
        public let items: [Item]?
        public let item: Item?
        public let count: Int?
        public let total: Double?
        public let address: Address?
        public let hasAddress: Bool?
        public let eta: String?
        public let mode: String?
    }

    public struct Item: Decodable {
        public let cartItemId: String?
        public let productId: String?
        public let title: String
        public let skuLabel: String?
        public let quantity: Int
        public let price: Double
        public let imageUrl: String?
        public let skus: [Product.SKU]?
    }

    public struct Option: Decodable, Identifiable {
        public var id: String { skuId }
        public let skuId: String
        public let label: String
        public let price: Double?
        public let selectionOption: String?
    }
}

public struct ChatAction: Decodable {
    public let type: String
    public let label: String?
    public let route: String?
    public let orderId: String?
    public let selectionId: String?
    public let selectionOption: String?
    public let skuId: String?
    public let confirmation: String?
    public let checkoutUrl: URL?
    public let cartItemId: String?
    public let productId: String?
    public let quantity: Int?

    public var paymentOrder: String? {
        if let orderId { return orderId }
        guard let route, let parts = URLComponents(string: route),
              ["/cart", "cart"].contains(parts.path) else { return nil }
        return parts.queryItems?.first(where: { $0.name == "payment" })?.value
    }
}

public struct ReportOrder: Decodable, Identifiable {
    public var id: String { orderId }
    public let orderId: String
    public let report: Report?
    public let category: String?

    public struct Report: Decodable {
        public let category: String
        public let budgetFen: Int
        public let candidateCount: Int
        public let limitations: String?
        public let products: [Entry]
    }

    public struct Entry: Decodable, Identifiable {
        public var id: String { productId }
        public let productId: String
        public let title: String
        public let priceFen: Int
        public let comparisonRole: String?
        public let description: String?
        public let faq: [Product.FAQ]?
        public let review: String?
    }
}

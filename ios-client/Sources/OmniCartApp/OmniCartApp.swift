import SwiftUI
#if os(iOS)
import UIKit
#else
import AppKit
#endif
#if canImport(OmniCartCore)
import OmniCartCore
#endif

@main
struct OmniCartApp: App {
    @State private var state = AppState()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(state)
                .tint(Theme.accent)
        }
    }
}

private struct RootView: View {
    @Environment(AppState.self) private var state
    @State private var cartCount = 0

    var body: some View {
        @Bindable var state = state
        TabView(selection: $state.tab) {
            ChatView().tabItem { Label("欧米对话", systemImage: "bubble.left") }.tag(AppState.Tab.chat)
            CatalogView().tabItem { Label("商品", systemImage: "storefront") }.tag(AppState.Tab.shop)
            NavigationStack { ReportsView() }
                .tabItem { Label("选购报告", systemImage: "doc.text") }.tag(AppState.Tab.reports)
            CartView().tabItem { Label("购物车", systemImage: "cart") }
                .badge(cartCount).tag(AppState.Tab.cart)
            AccountView().tabItem { Label("我的", systemImage: "person.crop.circle") }.tag(AppState.Tab.account)
        }
        .task { await state.restore() }
        .task(id: "\(state.user?.userId ?? ""):\(state.baseURL):\(state.cartRevision)") {
            guard let userID = state.user?.userId else {
                cartCount = 0
                return
            }
            let api = state.api
            if let cart: Cart = try? await api.request(["api", "cart"]),
               !Task.isCancelled, state.user?.userId == userID, state.baseURL == api.baseURL {
                cartCount = cart.items.reduce(0) { $0 + $1.quantity }
            }
        }
        .alert("欧米", isPresented: Binding(
            get: { state.notice != nil }, set: { if !$0 { state.notice = nil } }
        )) {
            Button("好", role: .cancel) { state.notice = nil }
        } message: {
            Text(state.notice ?? "")
        }
        .sheet(item: $state.paymentLink) { link in
            PaymentView(orderID: link.id)
        }
    }
}

enum Theme {
    static let accent = adaptive(0x256BFF, 0x4D8BFF)
    static let page = adaptive(0xF2F6FF, 0x0D0D14)
    static let surface = adaptive(0xFFFFFF, 0x14141F)
    static let softBlue = adaptive(0xEAF1FF, 0x203353)
    static let ink = adaptive(0x1A1C1E, 0xE8E8F0)
    static let muted = adaptive(0x596174, 0xB4B8C8)
    static let line = adaptive(0xE2E8F0, 0x33384D)
    static let productBackground = Color(red: 0.93, green: 0.95, blue: 0.99)
    static let priceColor = adaptive(0xD72A2A, 0xFF8080)

    static var pageGradient: some View {
        ZStack {
            page
            RadialGradient(colors: [accent.opacity(0.16), .clear], center: .topLeading, startRadius: 12, endRadius: 405)
        }
        .ignoresSafeArea()
    }

    private static func adaptive(_ light: UInt32, _ dark: UInt32) -> Color {
        func components(_ value: UInt32) -> (CGFloat, CGFloat, CGFloat) {
            (CGFloat((value >> 16) & 255) / 255,
             CGFloat((value >> 8) & 255) / 255,
             CGFloat(value & 255) / 255)
        }
        #if os(iOS)
        return Color(uiColor: UIColor { appearance in
            let (r, g, b) = components(appearance.userInterfaceStyle == .dark ? dark : light)
            return UIColor(red: r, green: g, blue: b, alpha: 1)
        })
        #else
        return Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let (r, g, b) = components(isDark ? dark : light)
            return NSColor(srgbRed: r, green: g, blue: b, alpha: 1)
        })
        #endif
    }

    static func price(_ value: Double) -> String {
        "¥" + String(format: "%.2f", value)
    }

    static func paymentStatus(_ status: String) -> String {
        switch status {
        case "quoted": return "待核对"
        case "pending": return "待付款"
        case "paid": return "已付款"
        case "closed": return "已关闭"
        case "refunded": return "已退款"
        case "partially_refunded": return "部分退款"
        case "shipped": return "已发货"
        default: return status
        }
    }
}

struct OmiBrandImage: View {
    @Environment(\.colorScheme) private var colorScheme
    var hero = false

    var body: some View {
        Group {
            if let image = brand {
                image.resizable().scaledToFit()
            } else {
                Image(systemName: "bubble.left.fill")
                    .resizable()
                    .scaledToFit()
                    .padding(6)
                    .foregroundStyle(Theme.accent)
            }
        }
        .accessibilityHidden(true)
    }

    private var brand: Image? {
        #if SWIFT_PACKAGE
        let bundle = Bundle.module
        #else
        let bundle = Bundle.main
        #endif
        let name = hero ? "omi-perch" : (colorScheme == .dark ? "omi-logo-dark" : "omi-logo-light")
        guard let url = bundle.url(forResource: name, withExtension: "png", subdirectory: "Brand") else { return nil }
        #if os(iOS)
        return UIImage(contentsOfFile: url.path).map { Image(uiImage: $0) }
        #else
        return NSImage(contentsOf: url).map { Image(nsImage: $0) }
        #endif
    }
}

struct ProductImage: View {
    let url: URL?

    var body: some View {
        AsyncImage(url: url) { image in
            image.resizable().scaledToFit()
        } placeholder: {
            Image(systemName: "bag").font(.title3).foregroundStyle(Theme.muted)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Theme.productBackground)
        .clipped()
        .accessibilityHidden(true)
    }
}

struct ScreenError: View {
    let text: String
    let retry: () -> Void

    var body: some View {
        ContentUnavailableView {
            Label("暂时无法加载", systemImage: "exclamationmark.arrow.trianglehead.2.clockwise.rotate.90")
        } description: {
            Text(text)
        } actions: {
            Button("重试", action: retry).buttonStyle(.bordered)
        }
    }
}

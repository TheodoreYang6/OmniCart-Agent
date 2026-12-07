import SwiftUI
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

    var body: some View {
        @Bindable var state = state
        TabView(selection: $state.tab) {
            ChatView().tabItem { Label("欧米", systemImage: "bubble.left.and.sparkles") }.tag(AppState.Tab.chat)
            CatalogView().tabItem { Label("逛商城", systemImage: "square.grid.2x2") }.tag(AppState.Tab.shop)
            CartView().tabItem { Label("购物车", systemImage: "cart") }.tag(AppState.Tab.cart)
            AccountView().tabItem { Label("我的", systemImage: "person.crop.circle") }.tag(AppState.Tab.account)
        }
        .task { await state.restore() }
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
    static let accent = Color(red: 0.09, green: 0.39, blue: 0.30)
    static let muted = Color(red: 0.40, green: 0.33, blue: 0.24)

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

struct ProductImage: View {
    let url: URL?

    var body: some View {
        AsyncImage(url: url) { image in
            image.resizable().scaledToFill()
        } placeholder: {
            Rectangle().fill(.quaternary).overlay {
                Image(systemName: "bag").font(.title3).foregroundStyle(.secondary)
            }
        }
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

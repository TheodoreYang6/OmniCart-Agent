import SwiftUI
#if canImport(OmniCartCore)
import OmniCartCore
#endif

struct CartView: View {
    @Environment(AppState.self) private var state
    @State private var cart: Cart?
    @State private var activePayment: CartPayment?
    @State private var cancellations: [CartPayment.Cancellation] = []
    @State private var paymentEnabled = false
    @State private var failure: String?
    @State private var paymentIssue: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Group {
                if state.user == nil {
                    ContentUnavailableView {
                        Label("登录后查看购物车", systemImage: "cart")
                    } actions: {
                        Button("去登录") { state.tab = .account }.buttonStyle(.borderedProminent)
                    }
                } else if let failure { ScreenError(text: failure) { Task { await load() } } }
                else if let cart {
                    List {
                        if let activePayment {
                            Section("待付款") {
                                Button("核对订单 · \(Theme.price(Double(activePayment.amountFen) / 100))") {
                                    state.openPayment(activePayment.id)
                                }
                            }
                        }
                        if !cancellations.isEmpty {
                            Section("取消中的订单") {
                                ForEach(cancellations) { order in
                                    Button(order.firstItemTitle) { state.openPayment(order.id) }
                                }
                            }
                        }
                        if let paymentIssue { Text(paymentIssue).foregroundStyle(.secondary).font(.footnote) }
                        if cart.items.isEmpty {
                            ContentUnavailableView("购物车是空的", systemImage: "cart",
                                                   description: Text("进商城挑选商品，或请欧米帮你找。"))
                        } else {
                            let allSelected = cart.items.allSatisfy(\.selected)
                            Button(allSelected ? "取消全选" : "全选", systemImage: allSelected ? "checkmark.circle.fill" : "circle") {
                                selectAll(!allSelected)
                            }
                            .disabled(busy)
                            Section("购物车商品") {
                                ForEach(cart.items) { item in
                                    cartRow(item)
                                        .swipeActions {
                                            Button("删除", role: .destructive) { update(item, remove: true) }
                                        }
                                }
                            }
                        }
                    }
                    .refreshable { await load() }
                    .safeAreaInset(edge: .bottom) {
                        if !cart.items.isEmpty { checkout(cart) }
                    }
                } else { ProgressView() }
            }
            .navigationTitle("购物车")
            .task(id: "\(state.cartRevision):\(state.user?.userId ?? "")") {
                if state.user != nil { await load() } else { cart = nil }
            }
        }
    }

    private func cartRow(_ item: Cart.Item) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Button {
                update(item, selected: !item.selected)
            } label: {
                Image(systemName: item.selected ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .accessibilityLabel(item.selected ? "取消勾选" : "勾选")
            }
            .buttonStyle(.borderless)
            ProductImage(url: state.api.assetURL(item.imageUrl))
                .frame(width: 54, height: 54)
                .clipShape(RoundedRectangle(cornerRadius: 9))
            VStack(alignment: .leading, spacing: 5) {
                Text(item.title).font(.subheadline.weight(.semibold))
                if let sku = item.skuLabel, !sku.isEmpty { Text(sku).font(.caption).foregroundStyle(.secondary) }
                Text(Theme.price(item.price)).font(.subheadline.bold()).foregroundStyle(Theme.priceColor)
                HStack {
                    Button("减一件", systemImage: "minus.circle") { update(item, quantity: item.quantity - 1) }
                        .disabled(item.quantity <= 1)
                    Text("\(item.quantity)").monospacedDigit()
                    Button("加一件", systemImage: "plus.circle") { update(item, quantity: item.quantity + 1) }
                        .disabled(item.quantity >= 99)
                    Spacer()
                    Button("删除商品", systemImage: "trash", role: .destructive) { update(item, remove: true) }
                        .foregroundStyle(.red)
                }
                .labelStyle(.iconOnly)
                .buttonStyle(.borderless)
            }
        }
        .disabled(busy)
    }

    private func checkout(_ cart: Cart) -> some View {
        HStack {
            VStack(alignment: .leading) {
                Text("已选合计").font(.caption).foregroundStyle(.secondary)
                Text(Theme.price(cart.totalPrice)).font(.title3.bold()).monospacedDigit()
            }
            Spacer()
            Button(paymentEnabled ? "核对并结算" : "支付暂未开通") { quote(cart) }
                .buttonStyle(.borderedProminent)
                .disabled(!paymentEnabled || !cart.items.contains(where: \.selected) || busy)
        }
        .padding()
        .background(.regularMaterial)
    }

    private func load() async {
        failure = nil
        let revision = state.cartRevision
        do {
            let api = state.api
            let updated: Cart = try await api.request(["api", "cart"])
            guard revision == state.cartRevision, !Task.isCancelled else { return }
            cart = updated
            activePayment = nil
            cancellations = []
            paymentEnabled = false
            paymentIssue = nil
            guard state.user != nil else { return }
            do {
                let service: CartPayment.Service = try await api.request(["api", "cart-payments", "service"])
                guard revision == state.cartRevision, !Task.isCancelled else { return }
                paymentEnabled = service.enabled
                if service.canViewOrders {
                    async let active: CartPayment? = api.request(["api", "cart-payments", "active"])
                    async let pending: [CartPayment.Cancellation] = api.request(["api", "cart-payments", "cancellations"])
                    let (order, cancelList) = try await (active, pending)
                    guard revision == state.cartRevision, !Task.isCancelled else { return }
                    activePayment = order
                    cancellations = cancelList
                }
            } catch {
                if revision == state.cartRevision, !Task.isCancelled { paymentIssue = error.localizedDescription }
            }
        } catch {
            if revision == state.cartRevision, !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private func update(_ item: Cart.Item, quantity: Int? = nil, selected: Bool? = nil, remove: Bool = false) {
        guard !busy else { return }
        busy = true
        Task {
            defer { busy = false }
            do {
                let api = state.api
                let path = ["api", "cart", "items", item.id]
                if remove {
                    let result: OK = try await api.request(path, method: "DELETE")
                    guard result.ok else { throw APIError.server("这件商品已经移除，请刷新购物车。") }
                } else {
                    var body: [String: Any] = [:]
                    body["quantity"] = quantity
                    body["selected"] = selected
                    let _: Cart.Item = try await api.request(path, method: "PUT", body: body)
                }
                state.cartRevision += 1
            } catch { state.present(error) }
        }
    }

    private func quote(_ cart: Cart) {
        guard !busy else { return }
        busy = true
        let api = state.api
        Task {
            defer { busy = false }
            do {
                let quote: CartPayment = try await api.request(
                    ["api", "cart-payments", "orders"], method: "POST",
                    body: ["item_ids": cart.items.filter(\.selected).map(\.id)]
                )
                guard api.baseURL == state.baseURL, state.user != nil else { return }
                state.openPayment(quote.id)
            } catch { state.present(error) }
        }
    }

    private func selectAll(_ selected: Bool) {
        guard !busy else { return }
        busy = true
        let api = state.api
        Task {
            defer { busy = false }
            do {
                let result: OK = try await api.request(["api", "cart", "select-all"], method: "POST", query: [
                    URLQueryItem(name: "selected", value: selected ? "true" : "false")
                ])
                guard result.ok else { throw APIError.server("勾选未保存，请重试。") }
                if api.baseURL == state.baseURL { state.cartRevision += 1 }
            } catch { state.present(error) }
        }
    }

    private struct OK: Decodable { let ok: Bool }
}

struct PaymentView: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @State private var payment: CartPayment?
    @State private var failure: String?
    @State private var busy = false
    @State private var askCancel = false
    @State private var returningFromCheckout = false
    let orderID: String

    var body: some View {
        NavigationStack {
            Group {
                if let payment {
                    Form {
                        Section("订单状态") {
                            LabeledContent("状态", value: payment.cancelRequested ? "正在取消" : Theme.paymentStatus(payment.status))
                            LabeledContent("应付", value: Theme.price(Double(payment.amountFen) / 100))
                            if let trade = payment.tradeNo { LabeledContent("交易号", value: trade) }
                            if payment.expired && payment.status == "quoted" { Text("这笔报价已过期。") }
                        }
                        Section("商品") {
                            ForEach(Array(payment.items.enumerated()), id: \.offset) { _, item in
                                LabeledContent {
                                    Text("\(Theme.price(item.price)) × \(item.quantity)")
                                } label: {
                                    Text(item.title)
                                    if let sku = item.skuLabel, !sku.isEmpty {
                                        Text(sku).font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                        if let address = payment.address, !address.formatted.isEmpty {
                            Section("收货地址") {
                                Text(address.name ?? "")
                                Text(address.formatted)
                            }
                        }
                        if let failure { Text(failure).foregroundStyle(.red) }
                        Section {
                            if payment.status == "quoted" && !payment.expired {
                                Button(payment.mode == "demo" ? "确认演示订单" : "确认并前往支付宝") {
                                    perform("confirm", body: ["confirmed": true], openCheckout: true)
                                }
                                .accessibilityIdentifier("confirm-payment")
                            }
                            if payment.directPurchase == true && ((payment.status == "quoted" && payment.expired) || payment.status == "closed") {
                                Button("重新报价") { perform("requote") }
                            }
                            if payment.status == "pending" {
                                if !payment.cancelRequested && payment.mode == "demo" && !payment.expired {
                                    Button("模拟付款成功") { perform("demo-pay", body: ["confirmed": true]) }
                                } else if !payment.cancelRequested && !payment.expired && payment.mode != "demo" {
                                    Button("打开支付宝收银台") {
                                        perform("confirm", body: ["confirmed": true], openCheckout: true)
                                    }
                                }
                                Button("查询支付结果") { perform("refresh") }
                                if !payment.cancelRequested {
                                    Button("取消订单", role: .destructive) { askCancel = true }
                                }
                            }
                        }
                        .disabled(busy)
                    }
                } else if let failure {
                    ScreenError(text: failure) { Task { await load() } }
                } else { ProgressView() }
            }
            .navigationTitle("支付核对")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } } }
            .task { await load() }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active && returningFromCheckout && !busy {
                    returningFromCheckout = false
                    perform("refresh")
                }
            }
            .confirmationDialog("取消这笔支付订单？", isPresented: $askCancel, titleVisibility: .visible) {
                Button("确认取消", role: .destructive) { perform("cancel", body: ["confirmed": true]) }
            }
        }
    }

    private func load() async {
        failure = nil
        do {
            payment = try await state.api.request(["api", "cart-payments", "orders", orderID])
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private func perform(_ action: String, body: [String: Any]? = nil, openCheckout: Bool = false) {
        guard !busy else { return }
        busy = true
        failure = nil
        let id = payment?.id ?? orderID
        Task {
            defer { busy = false }
            do {
                let result: CartPayment = try await state.api.request(
                    ["api", "cart-payments", "orders", id, action], method: "POST", body: body
                )
                payment = result
                state.cartRevision += 1
                if openCheckout, let url = result.checkoutUrl, url.scheme == "https" {
                    returningFromCheckout = true
                    openURL(url) { accepted in
                        if !accepted {
                            returningFromCheckout = false
                            failure = "无法打开支付宝收银台，请从订单页重试。"
                        }
                    }
                } else if openCheckout, result.mode != "demo" {
                    failure = "支付服务未提供可用的 HTTPS 收银台地址。"
                }
            } catch { failure = error.localizedDescription }
        }
    }
}

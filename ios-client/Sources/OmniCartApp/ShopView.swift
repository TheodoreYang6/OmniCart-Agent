import SwiftUI
#if canImport(OmniCartCore)
import OmniCartCore
#endif

struct CatalogView: View {
    @Environment(AppState.self) private var state
    @State private var query = ""
    @State private var category = "全部"
    @State private var products: [Product] = []
    @State private var total = 0
    @State private var page = 0
    @State private var loading = false
    @State private var failure: String?
    @State private var loadID = UUID()
    private let categories = ["全部", "数码电子", "美妆护肤", "服饰运动", "食品饮料", "家居用品", "母婴用品", "运动户外", "个护清洁"]

    private struct CatalogQuery: Equatable {
        let server: URL
        let keyword: String
        let category: String
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                Picker("商品分类", selection: $category) {
                    ForEach(categories, id: \.self) { Text($0) }
                }
                .padding(.vertical, 8)
                if products.isEmpty {
                    if let failure { ScreenError(text: failure) { Task { await load(reset: true) } } }
                    else if loading { ProgressView().padding(40) }
                    else { ContentUnavailableView("没有找到商品", systemImage: "magnifyingglass") }
                } else {
                    Text("\(total) 件商品")
                        .font(.footnote).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 153), spacing: 12)], spacing: 12) {
                        ForEach(products) { product in
                            NavigationLink(value: product.id) { ProductTile(product: product) }
                                .buttonStyle(.plain)
                        }
                    }
                    if let failure { Text(failure).font(.footnote).foregroundStyle(.secondary).padding() }
                    if products.count < total {
                        Button(loading ? "正在加载" : "查看更多") { Task { await load(reset: false) } }
                            .buttonStyle(.bordered)
                            .disabled(loading)
                            .padding()
                    }
                }
            }
            .padding(.horizontal)
            .background { Theme.pageGradient }
            .navigationTitle("商品")
            .navigationDestination(for: String.self) { ProductDetailView(productID: $0) }
            .searchable(text: $query, prompt: "搜索商品、品牌或品类")
            .refreshable { await load(reset: true) }
            .task(id: CatalogQuery(server: state.baseURL, keyword: query, category: category)) {
                await load(reset: true, debounce: !query.isEmpty)
            }
        }
    }

    private func load(reset: Bool, debounce: Bool = false) async {
        guard reset || !loading else { return }
        let id = UUID()
        loadID = id
        loading = true
        failure = nil
        if reset { products = []; page = 0; total = 0 }
        defer { if loadID == id { loading = false } }
        do {
            if debounce { try await Task.sleep(for: .milliseconds(250)) }
            let next = page + 1
            let keyword = query.trimmingCharacters(in: .whitespacesAndNewlines)
            var parameters = [
                URLQueryItem(name: "page", value: String(next)),
                URLQueryItem(name: "page_size", value: "24")
            ]
            if !keyword.isEmpty { parameters.append(.init(name: "keyword", value: keyword)) }
            if category != "全部" { parameters.append(.init(name: "category", value: category)) }
            let response: CatalogPage = try await state.api.request(["api", "products"], query: parameters)
            guard loadID == id, !Task.isCancelled else { return }
            products += response.items
            total = response.total
            page = next
        } catch {
            if loadID == id, !Task.isCancelled { failure = error.localizedDescription }
        }
    }
}

struct ProductTile: View {
    @Environment(AppState.self) private var state
    let product: Product

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ProductImage(url: state.api.assetURL(product.imageUrls?.first))
                .frame(height: 124)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            if let brand = product.brand, !brand.isEmpty {
                Text(brand).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Text(product.title).font(.subheadline.weight(.semibold)).lineLimit(2, reservesSpace: true)
            if let price = product.price {
                Text(Theme.price(price)).font(.subheadline.bold()).foregroundStyle(Theme.priceColor).monospacedDigit()
            }
            if let reason = product.recommendationReason, !reason.isEmpty {
                Text(reason).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(9)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 16))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Theme.line))
        .accessibilityElement(children: .combine)
    }
}

struct ProductDetailView: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var product: Product?
    @State private var sku: String?
    @State private var quantity = 1
    @State private var failure: String?
    @State private var adding = false
    let productID: String
    var summaryQuery = ""

    var body: some View {
        Group {
            if let failure { ScreenError(text: failure) { Task { await load() } } }
            else if let product {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        ProductImage(url: state.api.assetURL(product.imageUrls?.first))
                            .frame(height: 245)
                            .clipShape(RoundedRectangle(cornerRadius: 20))
                        if let brand = product.brand { Text(brand).foregroundStyle(.secondary) }
                        Text(product.title).font(.title2.bold())
                        let chosenPrice = product.skus?.first { $0.id == sku }?.price
                        if let price = (chosenPrice ?? 0) > 0 ? chosenPrice : product.price {
                            Text(Theme.price(price)).font(.title3.bold()).foregroundStyle(Theme.priceColor)
                        }
                        if let skus = product.skus, !skus.isEmpty {
                            Picker("规格", selection: $sku) {
                                Text("请选择").tag(String?.none)
                                ForEach(skus) { option in Text(option.label).tag(Optional(option.id)) }
                            }
                        }
                        Stepper("数量 \(quantity)", value: $quantity, in: 1...99)
                        HStack {
                            Button("问欧米", systemImage: "sparkles") {
                                state.ask(productID: product.id, title: product.title); dismiss()
                            }
                            Button("同类对比", systemImage: "square.split.2x1") {
                                state.ask(productID: product.id, title: product.title, compare: true); dismiss()
                            }
                        }
                        .buttonStyle(.bordered)
                        .disabled(state.requestInProgress)
                        ProductSummary(productID: product.id, query: summaryQuery)
                        if let description = product.marketingDescription, !description.isEmpty {
                            Divider()
                            Text("商品介绍").font(.headline)
                            Text(description).foregroundStyle(.secondary)
                        }
                        if let faq = product.officialFaq, !faq.isEmpty {
                            Divider()
                            Text("常见问题").font(.headline)
                            ForEach(Array(faq.prefix(5).enumerated()), id: \.offset) { _, item in
                                VStack(alignment: .leading) {
                                    Text(item.question).font(.subheadline.bold())
                                    Text(item.answer).font(.subheadline).foregroundStyle(.secondary)
                                }
                            }
                        }
                        if let reviews = product.userReviews, !reviews.isEmpty {
                            Divider()
                            Text("评价样本").font(.headline)
                            ForEach(Array(reviews.prefix(4).enumerated()), id: \.offset) { _, item in
                                VStack(alignment: .leading) {
                                    Text("\(item.nickname) · \(String(format: "%.1f", item.rating)) 分").font(.subheadline.bold())
                                    Text(item.content).font(.subheadline).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    .padding()
                    .frame(maxWidth: 680)
                    .frame(maxWidth: .infinity)
                }
                .safeAreaInset(edge: .bottom) {
                    Button(state.user == nil ? "登录后加购" : (adding ? "正在加入" : "加入购物车"), systemImage: "cart.badge.plus") {
                        guard state.user != nil else {
                            state.tab = .account
                            dismiss()
                            return
                        }
                        adding = true
                        Task {
                            defer { adding = false }
                            do { try await state.add(product, sku: sku, quantity: quantity) }
                            catch { state.present(error) }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(adding || (state.user != nil && product.skus?.isEmpty == false && sku == nil))
                    .padding()
                    .frame(maxWidth: .infinity)
                    .background(.regularMaterial)
                }
            } else { ProgressView() }
        }
        .navigationTitle("商品详情")
        .task(id: productID) { await load() }
    }

    private func load() async {
        failure = nil
        do {
            let response: Product = try await state.api.request(["api", "products", productID])
            product = response
            sku = response.skus?.count == 1 ? response.skus?.first?.id : nil
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }
}

private struct ProductSummary: View {
    @Environment(AppState.self) private var state
    @State private var text = ""
    @State private var failure: String?
    @State private var retry = 0
    let productID: String
    let query: String

    private struct Request: Equatable {
        let server: URL
        let productID: String
        let query: String
        let retry: Int
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("欧米 AI 摘要", systemImage: "sparkles").font(.headline)
            if !text.isEmpty { Text(text).textSelection(.enabled) }
            if let failure {
                Text(failure).font(.footnote).foregroundStyle(.secondary)
                Button("重新生成") { retry += 1 }.buttonStyle(.bordered)
            } else if text.isEmpty {
                ProgressView("正在生成摘要")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.softBlue, in: RoundedRectangle(cornerRadius: 14))
        .task(id: Request(server: state.baseURL, productID: productID, query: query, retry: retry)) {
            text = ""
            failure = nil
            do {
                try await state.api.streamProductSummary(productID, query: query) { chunk in
                    if !Task.isCancelled { text += chunk }
                }
            } catch {
                if !Task.isCancelled { failure = error.localizedDescription }
            }
        }
    }
}

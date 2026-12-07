import SwiftUI
#if canImport(OmniCartCore)
import OmniCartCore
#endif

struct AccountView: View {
    private enum AuthMode: String, CaseIterable {
        case login = "登录"
        case register = "注册"
    }

    @Environment(AppState.self) private var state
    @State private var authMode: AuthMode = .login
    @State private var authError: String?
    @State private var username = ""
    @State private var password = ""
    @State private var email = ""
    @State private var phone = ""
    @State private var server = ""
    @State private var verifiedServer: String?
    @State private var busy = false
    @State private var logoutConfirmation = false

    var body: some View {
        NavigationStack {
            Form {
                if let user = state.user {
                    Section("账户") {
                        Label(user.username, systemImage: "person.crop.circle.fill").font(.headline)
                        Button("退出登录", role: .destructive) { logoutConfirmation = true }.disabled(busy)
                    }
                    Section("购物") {
                        NavigationLink("我的订单") { OrdersView() }
                        NavigationLink("收货地址") { AddressesView() }
                        NavigationLink("选购报告") { ReportsView() }
                        NavigationLink("购物偏好") { PreferencesView() }
                    }
                } else if state.profileLoading {
                    ProgressView("正在恢复登录")
                } else {
                    authForm
                }
                Section("后端服务") {
                    LabeledContent("当前服务", value: state.baseURL == OmniCartAPI.webServerURL ? "网页版正式服务" : "自定义服务")
                    TextField("服务地址", text: $server).textContentType(.URL).autocorrectionDisabled()
                    Button("检验并保存地址") {
                        selectServer(server)
                    }
                    .disabled(busy || server.isEmpty)
                    if state.baseURL != OmniCartAPI.webServerURL {
                        Button("切换到网页版正式服务") { selectServer(OmniCartAPI.webServerURL.absoluteString) }
                            .disabled(busy)
                    }
                    if let verifiedServer, verifiedServer == server {
                        Label("服务已连通", systemImage: "checkmark.circle").font(.footnote)
                    }
                }
            }
            .formStyle(.grouped)
            .navigationTitle("我的")
            .onAppear { server = state.baseURL.absoluteString }
            .confirmationDialog("退出当前账户？", isPresented: $logoutConfirmation, titleVisibility: .visible) {
                Button("退出登录", role: .destructive) { perform { try await state.logout() } }
            }
        }
    }

    private var authForm: some View {
        Section {
            Picker("账户操作", selection: $authMode) {
                ForEach(AuthMode.allCases, id: \.self) { mode in
                    Text(mode.rawValue).tag(mode)
                }
            }
            .pickerStyle(.segmented)
            TextField("用户名", text: $username)
                .textContentType(.username)
                .autocorrectionDisabled()
            SecureField("密码", text: $password)
                .textContentType(authMode == .register ? .newPassword : .password)
            if authMode == .register {
                TextField("邮箱（选填）", text: $email).textContentType(.emailAddress)
                    .autocorrectionDisabled()
                TextField("手机号（选填）", text: $phone).textContentType(.telephoneNumber)
            }
            if let authError {
                Text(authError).font(.footnote).foregroundStyle(Theme.priceColor)
            }
            Button(authMode == .register ? "创建账户" : "登录") { authenticate() }
        } footer: {
            if authMode == .register {
                Text("用户名需 2–32 个字符，密码需 8–64 个字符。")
            }
        }
        .disabled(busy)
        .onChange(of: authMode) { _, _ in authError = nil }
        .onChange(of: username) { _, _ in authError = nil }
        .onChange(of: password) { _, _ in authError = nil }
    }

    private func authenticate() {
        guard !busy else { return }
        let name = username.trimmingCharacters(in: .whitespacesAndNewlines)
        let register = authMode == .register
        if name.isEmpty || password.isEmpty {
            authError = "请输入用户名和密码。"
            return
        }
        if register && !(2...32).contains(name.unicodeScalars.count) {
            authError = "用户名需 2–32 个字符。"
            return
        }
        if register && !(8...64).contains(password.unicodeScalars.count) {
            authError = "密码需 8–64 个字符。"
            return
        }

        authError = nil
        busy = true
        Task {
            defer { busy = false }
            do {
                try await state.authenticate(username: name, password: password, register: register, email: email, phone: phone)
                password = ""
                email = ""
                phone = ""
                authMode = .login
            } catch APIError.status(409, _) where register {
                authError = "用户名已被使用，请换一个。"
            } catch APIError.status(401, _) where !register {
                authError = "用户名或密码不正确。"
            } catch is CancellationError {
                return
            } catch {
                authError = error.localizedDescription
            }
        }
    }

    private func selectServer(_ input: String) {
        perform {
            verifiedServer = nil
            try await state.setServer(input)
            server = state.baseURL.absoluteString
            verifiedServer = server
        }
    }

    private func perform(_ action: @escaping () async throws -> Void) {
        guard !busy else { return }
        busy = true
        Task {
            defer { busy = false }
            do { try await action() }
            catch { state.present(error) }
        }
    }
}

struct AddressesView: View {
    @Environment(AppState.self) private var state
    @State private var addresses: [Address]?
    @State private var failure: String?
    @State private var editor: Editor?
    @State private var deletion: Address?

    var body: some View {
        Group {
            if state.user == nil {
                ContentUnavailableView("登录后管理收货地址", systemImage: "person.crop.circle")
            } else if let failure {
                ScreenError(text: failure) { Task { await load() } }
            } else if let addresses {
                List {
                    if addresses.isEmpty { Text("还没有收货地址").foregroundStyle(.secondary) }
                    ForEach(addresses) { item in
                        VStack(alignment: .leading, spacing: 5) {
                            HStack {
                                Text(item.name ?? "").font(.headline)
                                if item.isDefault == true { Text("默认").font(.caption).foregroundStyle(Theme.accent) }
                            }
                            Text(item.phone ?? "")
                            Text(item.formatted).foregroundStyle(.secondary)
                            HStack {
                                Button("编辑地址") { editor = Editor(address: item) }
                                Button("删除地址", role: .destructive) { deletion = item }
                            }
                            .buttonStyle(.borderless)
                        }
                    }
                }
                .refreshable { await load() }
            } else { ProgressView() }
        }
        .navigationTitle("收货地址")
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("新增地址", systemImage: "plus") { editor = Editor(address: nil) }
                    .disabled(state.user == nil)
            }
        }
        .sheet(item: $editor) { item in
            AddressEditor(address: item.address) { await load() }
        }
        .confirmationDialog("删除这条地址？", isPresented: Binding(
            get: { deletion != nil }, set: { if !$0 { deletion = nil } }
        ), titleVisibility: .visible) {
            Button("删除", role: .destructive) {
                if let id = deletion?.addressId { Task { await remove(id) } }
                deletion = nil
            }
        }
        .task(id: state.user?.userId) { if state.user != nil { await load() } }
    }

    private func load() async {
        failure = nil
        do {
            let response: Response = try await state.api.request(["api", "addresses"])
            addresses = response.addresses
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private func remove(_ id: String) async {
        do {
            let result: Acknowledgement = try await state.api.request(["api", "addresses", id], method: "DELETE")
            guard result.ok else { throw APIError.server("删除失败，请刷新收货地址。") }
            await load()
        } catch { state.present(error) }
    }

    private struct Editor: Identifiable { let id = UUID(); let address: Address? }
    private struct Response: Decodable { let addresses: [Address] }
}

private struct AddressEditor: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var phone: String
    @State private var province: String
    @State private var city: String
    @State private var district: String
    @State private var detail: String
    @State private var isDefault: Bool
    @State private var busy = false
    @State private var failure: String?
    let address: Address?
    let didSave: () async -> Void

    init(address: Address?, didSave: @escaping () async -> Void) {
        self.address = address
        self.didSave = didSave
        _name = State(initialValue: address?.name ?? "")
        _phone = State(initialValue: address?.phone ?? "")
        _province = State(initialValue: address?.province ?? "")
        _city = State(initialValue: address?.city ?? "")
        _district = State(initialValue: address?.district ?? "")
        _detail = State(initialValue: address?.detail ?? "")
        _isDefault = State(initialValue: address?.isDefault ?? (address == nil))
    }

    var body: some View {
        NavigationStack {
            Form {
                TextField("收货人", text: $name).textContentType(.name)
                TextField("联系电话", text: $phone).textContentType(.telephoneNumber)
                TextField("省", text: $province)
                TextField("市", text: $city)
                TextField("区", text: $district)
                TextField("详细地址", text: $detail).textContentType(.fullStreetAddress)
                Toggle("设为默认地址", isOn: $isDefault)
                if let failure { Text(failure).foregroundStyle(.red) }
            }
            .formStyle(.grouped)
            .navigationTitle(address == nil ? "新增地址" : "编辑地址")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") { Task { await save() } }
                        .disabled(busy || [name, phone, detail].contains { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
                }
            }
        }
    }

    private func save() async {
        guard !busy else { return }
        busy = true
        failure = nil
        defer { busy = false }
        do {
            var path = ["api", "addresses"]
            if let id = address?.addressId { path.append(id) }
            let _: Address = try await state.api.request(path, method: address?.addressId == nil ? "POST" : "PUT", body: [
                "name": name, "phone": phone, "province": province, "city": city, "district": district,
                "detail": detail, "is_default": isDefault
            ])
            await didSave()
            dismiss()
        } catch { failure = error.localizedDescription }
    }
}

private struct OrdersView: View {
    @Environment(AppState.self) private var state
    @State private var orders: [Order]?
    @State private var failure: String?

    var body: some View {
        Group {
            if let failure { ScreenError(text: failure) { Task { await load() } } }
            else if let orders {
                if orders.isEmpty { ContentUnavailableView("还没有订单", systemImage: "shippingbox") }
                else {
                    List(orders) { order in
                        VStack(alignment: .leading, spacing: 7) {
                            LabeledContent(Theme.paymentStatus(order.status), value: Theme.price(order.totalPrice))
                                .font(.headline)
                            Text(order.id).font(.caption.monospaced()).foregroundStyle(.secondary)
                            ForEach(Array(order.items.enumerated()), id: \.offset) { _, item in
                                Text("\(item.title) × \(item.quantity)").font(.subheadline)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                    .refreshable { await load() }
                }
            } else { ProgressView() }
        }
        .navigationTitle("我的订单")
        .task { await load() }
    }

    private func load() async {
        failure = nil
        do {
            let result: Response = try await state.api.request(["api", "orders"])
            orders = result.orders
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private struct Response: Decodable { let orders: [Order] }
}

struct ReportsView: View {
    @Environment(AppState.self) private var state
    @State private var categories: [String] = []
    @State private var category = ""
    @State private var budget = ""
    @State private var orders: [ReportOrder] = []
    @State private var current: ReportOrder?
    @State private var failure: String?
    @State private var working = false

    var body: some View {
        Group {
            if state.user == nil {
                ContentUnavailableView {
                    Label("登录后生成选购报告", systemImage: "doc.text")
                } description: {
                    Text("按品类和预算免费生成报告，查看参考价格、常见问答和评价样本。")
                } actions: {
                    Button("去登录") { state.tab = .account }.buttonStyle(.borderedProminent)
                }
            }
            else {
                Form {
                    Section("免费生成") {
                        Picker("品类", selection: $category) {
                            Text("选择品类").tag("")
                            ForEach(categories, id: \.self) { Text($0).tag($0) }
                        }
                        TextField("预算（元）", text: $budget)
                        Button("生成报告") { if let fen = budgetFen { generate(fen) } }
                            .disabled(category.isEmpty || budgetFen == nil || working)
                        if let failure { Text(failure).foregroundStyle(.red) }
                    }
                    Section("历史报告") {
                        if orders.isEmpty { Text("暂无记录").foregroundStyle(.secondary) }
                        ForEach(orders) { order in
                            Button(order.category ?? order.id) { read(order.id) }.disabled(working)
                        }
                    }
                }
                .formStyle(.grouped)
                .refreshable { await load() }
            }
        }
        .navigationTitle("选购报告")
        .task(id: state.user?.userId) { if state.user != nil { await load() } }
        .sheet(item: $current) { order in
            NavigationStack {
                List {
                    if let report = order.report {
                        Section(report.category) {
                            LabeledContent("预算", value: Theme.price(Double(report.budgetFen) / 100))
                            LabeledContent("预算内候选", value: String(report.candidateCount))
                            if let limitations = report.limitations { Text(limitations).foregroundStyle(.secondary) }
                        }
                        ForEach(report.products) { product in
                            Section(product.title) {
                                LabeledContent(product.comparisonRole ?? "参考价", value: Theme.price(Double(product.priceFen) / 100))
                                if let description = product.description, !description.isEmpty { Text(description) }
                                if let faq = product.faq {
                                    ForEach(Array(faq.enumerated()), id: \.offset) { _, item in
                                        Text(item.question).bold()
                                        Text(item.answer)
                                    }
                                }
                                if let review = product.review, !review.isEmpty { Text(review).foregroundStyle(.secondary) }
                            }
                        }
                    } else { Text("报告正文暂不可用。") }
                }
                .navigationTitle("报告详情")
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { current = nil } } }
            }
        }
    }

    private var budgetFen: Int? {
        guard let amount = Decimal(string: budget.trimmingCharacters(in: .whitespacesAndNewlines), locale: .current),
              amount > 0, amount <= 1_000_000 else { return nil }
        let fen = NSDecimalNumber(decimal: amount * 100).intValue
        return fen > 0 ? fen : nil
    }

    private func load() async {
        failure = nil
        do {
            let api = state.api
            async let list: [String] = api.request(["api", "report-payments", "categories"])
            async let history: [ReportOrder] = api.request(["api", "report-payments", "orders"])
            (categories, orders) = try await (list, history)
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private func generate(_ fen: Int) {
        perform {
            current = try await state.api.request(["api", "report-payments", "orders"], method: "POST",
                body: ["category": category, "budget_fen": fen])
            await load()
        }
    }

    private func read(_ id: String) {
        perform { current = try await state.api.request(["api", "report-payments", "orders", id]) }
    }

    private func perform(_ action: @escaping () async throws -> Void) {
        guard !working else { return }
        working = true
        failure = nil
        Task {
            defer { working = false }
            do { try await action() }
            catch { failure = error.localizedDescription }
        }
    }
}

private struct PreferencesView: View {
    @Environment(AppState.self) private var state
    @State private var entries: [Entry] = []
    @State private var draft = ""
    @State private var failure: String?
    @State private var busy = false
    private let path = ["api", "preferences", "entries"]

    var body: some View {
        Form {
            Section("添加偏好") {
                TextField("例如：买耳机时优先轻便、支持降噪", text: $draft, axis: .vertical)
                Button("保存偏好") {
                    mutate(path, method: "PUT", body: ["raw_text": draft], clear: true)
                }
                .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || busy)
                if let failure { Text(failure).foregroundStyle(.red) }
            }
            Section("已保存") {
                ForEach(entries) { entry in
                    VStack(alignment: .leading, spacing: 8) {
                        Text(entry.category).font(.headline)
                        Text(entry.rawText)
                        HStack {
                            Button(entry.enabled ? "停用" : "启用") {
                                mutate(path + [entry.id, "toggle"], method: "PUT",
                                       query: [URLQueryItem(name: "enabled", value: entry.enabled ? "false" : "true")])
                            }
                            Button("删除", role: .destructive) { mutate(path + [entry.id], method: "DELETE") }
                        }
                        .buttonStyle(.borderless)
                    }
                    .disabled(busy)
                }
            }
        }
        .formStyle(.grouped)
        .navigationTitle("购物偏好")
        .task { await load() }
    }

    private func load() async {
        do {
            let response: Response = try await state.api.request(path)
            entries = response.entries
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private func mutate(_ path: [String], method: String, body: [String: Any]? = nil,
                        query: [URLQueryItem] = [], clear: Bool = false) {
        guard !busy else { return }
        busy = true
        failure = nil
        Task {
            defer { busy = false }
            do {
                let response: Acknowledgement = try await state.api.request(path, method: method, body: body, query: query)
                guard response.ok else { throw APIError.server("此偏好已变更，请重新加载。") }
                if clear { draft = "" }
                await load()
            } catch { failure = error.localizedDescription }
        }
    }

    private struct Entry: Decodable, Identifiable {
        var id: String { entryId }
        let entryId: String
        let category: String
        let rawText: String
        let enabled: Bool
    }

    private struct Response: Decodable { let entries: [Entry] }
}

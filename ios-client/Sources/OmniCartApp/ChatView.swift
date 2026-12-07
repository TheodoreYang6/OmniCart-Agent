import AVFoundation
import ImageIO
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers
#if os(iOS)
import UIKit
#endif
#if canImport(OmniCartCore)
import OmniCartCore
#endif

struct ChatView: View {
    @Environment(AppState.self) private var state
    @Environment(\.openURL) private var openURL
    @State private var draft = ""
    @State private var attachment: Data?
    @State private var photo: PhotosPickerItem?
    @State private var preparingPhoto = false
    @State private var showImageSource = false
    @State private var showPhotoLibrary = false
    @State private var history = false
    @State private var voice = false
    @State private var address = false
    @State private var orders = false
    @State private var pendingConfirmations: Set<String> = []
    @State private var updatingCart = false
    @State private var selectedProduct: ProductDestination?
    @State private var speechTask: Task<Void, Never>?
    @State private var speechPlayer: AVAudioPlayer?
    @State private var speakingMessage: String?
    #if os(iOS)
    @State private var showCamera = false
    #endif
    @FocusState private var focused: Bool

    private struct ProductDestination: Identifiable { let id: String; var query = "" }

    private let suggestions = [
        "推荐一款 2000 元内的降噪蓝牙耳机",
        "适合敏感肌的平价保湿面霜",
        "帮我挑一双适合跑步的运动鞋",
        "有没有适合送礼的高性价比零食"
    ]

    var body: some View {
        NavigationStack {
            GeometryReader { geometry in
                ScrollViewReader { scroll in
                    ScrollView {
                        if state.messages.isEmpty {
                            welcome
                                .frame(minHeight: max(0, geometry.size.height - 32))
                                .padding(.horizontal, 16)
                                .padding(.vertical, 16)
                        } else {
                            LazyVStack(alignment: .leading, spacing: 17) {
                                ForEach(state.messages) { bubble($0) }
                                if state.requestInProgress {
                                    HStack(spacing: 9) {
                                        OmiBrandImage().frame(width: 25, height: 25).clipShape(Circle())
                                        ProgressView().controlSize(.small)
                                        Text(state.stage).font(.footnote).foregroundStyle(Theme.muted)
                                    }
                                    .accessibilityIdentifier("chat-stage")
                                }
                                if let failure = state.chatFailure { failureCard(failure) }
                                Color.clear.frame(height: 1).id("bottom")
                            }
                            .padding(16)
                        }
                    }
                    .defaultScrollAnchor(.bottom)
                    .scrollDismissesKeyboard(.interactively)
                    .onChange(of: state.messages.count) { _, _ in
                        withAnimation(.easeOut(duration: 0.2)) { scroll.scrollTo("bottom") }
                    }
                }
            }
            .frame(maxWidth: 760)
            .frame(maxWidth: .infinity)
            .safeAreaInset(edge: .top, spacing: 0) { header }
            .safeAreaInset(edge: .bottom, spacing: 0) { composer }
            .background { Theme.pageGradient }
            #if os(iOS)
            .toolbar(.hidden, for: .navigationBar)
            #else
            .navigationTitle("欧米 · 购物智能体")
            #endif
            .photosPicker(isPresented: $showPhotoLibrary, selection: $photo, matching: .images)
            .confirmationDialog("上传商品照片", isPresented: $showImageSource, titleVisibility: .visible) {
                Button("从相册选取") { showPhotoLibrary = true }
                #if os(iOS)
                if UIImagePickerController.isSourceTypeAvailable(.camera) {
                    Button("拍摄商品照片") { showCamera = true }
                }
                #endif
            }
            .sheet(isPresented: $history) { HistoryView() }
            .sheet(isPresented: $voice) { VoiceView { draft = $0 } }
            .sheet(isPresented: $address) { NavigationStack { AddressesView() } }
            .sheet(isPresented: $orders) { NavigationStack { OrdersView() } }
            .sheet(item: $selectedProduct) { product in
                NavigationStack { ProductDetailView(productID: product.id, summaryQuery: product.query) }
            }
            .onChange(of: state.baseURL) { _, _ in draft = ""; attachment = nil; photo = nil; stopSpeech() }
            .onChange(of: state.messages.isEmpty) { _, empty in if empty { stopSpeech() } }
            .onDisappear { stopSpeech() }
            .task(id: photo) { await preparePhoto() }
            #if os(iOS)
            .fullScreenCover(isPresented: $showCamera) {
                CameraPicker { image in
                    showCamera = false
                    if let image { attachCameraPhoto(image) }
                }
                .ignoresSafeArea()
            }
            #endif
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            OmiBrandImage()
                .frame(width: 42, height: 42)
                .clipShape(RoundedRectangle(cornerRadius: 13))
                .overlay(RoundedRectangle(cornerRadius: 13).strokeBorder(Theme.accent.opacity(0.22)))
            VStack(alignment: .leading, spacing: 2) {
                Text("欧米 · 购物智能体").font(.subheadline.bold()).foregroundStyle(Theme.ink)
                Text("陪你聊着买 · 探索未来购物新范式")
                    .font(.caption2)
                    .foregroundStyle(Theme.muted)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
            Button { state.resetChat() } label: {
                Image(systemName: "plus").frame(width: 41, height: 44)
            }
            .accessibilityLabel("新对话")
            Button {
                if state.user != nil { history = true } else { state.tab = .account }
            } label: {
                Image(systemName: "clock.arrow.circlepath").frame(width: 41, height: 44)
            }
            .accessibilityLabel("对话历史")
        }
        .buttonStyle(.plain)
        .foregroundStyle(Theme.muted)
        .padding(.horizontal, 15)
        .padding(.vertical, 5)
        .background(Theme.surface)
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.line).frame(height: 1).accessibilityHidden(true) }
    }

    private var welcome: some View {
        VStack(spacing: 12) {
            OmiBrandImage(hero: true)
                .frame(width: 170, height: 148)
                .background {
                    Circle()
                        .fill(Theme.accent.opacity(0.20))
                        .frame(width: 120)
                        .blur(radius: 34)
                }
            VStack(spacing: 4) {
                Text("嗨，我是\(Text("欧米").foregroundStyle(Theme.accent))")
                    .font(.title2.bold())
                    .foregroundStyle(Theme.ink)
                    .accessibilityAddTraits(.isHeader)
                Text("你的专属购物小助手")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.accent)
            }

            HStack(spacing: 8) {
                welcomeAction("文字对话", symbol: "bubble.left") { focused = true }
                welcomeAction("语音输入", symbol: "mic") { voice = true }
                welcomeAction("拍图识物", symbol: "photo.badge.plus") { showImageSource = true }
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 8)], spacing: 8) {
                ForEach(suggestions, id: \.self) { sample in
                    Button {
                        send(sample)
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "sparkles").font(.caption).foregroundStyle(Theme.accent)
                            Text(sample)
                                .font(.caption)
                                .foregroundStyle(Theme.ink)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 9)
                        .frame(maxWidth: .infinity, minHeight: 46, alignment: .leading)
                        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 13))
                        .overlay(RoundedRectangle(cornerRadius: 13).strokeBorder(Theme.line))
                    }
                    .buttonStyle(.plain)
                    .disabled(state.requestInProgress || preparingPhoto)
                }
            }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: 520)
        .frame(maxWidth: .infinity)
    }

    private func welcomeAction(_ title: String, symbol: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 6) {
                Image(systemName: symbol)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.white)
                    .frame(width: 32, height: 32)
                    .background(Theme.accent, in: RoundedRectangle(cornerRadius: 10))
                Text(title).font(.caption.weight(.semibold)).foregroundStyle(Theme.ink)
            }
            .frame(maxWidth: .infinity, minHeight: 69)
            .padding(.horizontal, 3)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 15))
            .overlay(RoundedRectangle(cornerRadius: 15).strokeBorder(Theme.line))
        }
        .buttonStyle(.plain)
    }

    private func failureCard(_ failure: AppState.ChatFailure) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Label("本轮对话未完成", systemImage: "exclamationmark.circle")
                .font(.subheadline.weight(.semibold)).foregroundStyle(Theme.ink)
            Text(failure.detail).font(.footnote).foregroundStyle(Theme.muted)
            HStack {
                Button("重试这条消息", systemImage: "arrow.clockwise") { state.retryChat() }
                    .disabled(state.failedTurn == nil || state.requestInProgress)
                if failure.canCheckServer {
                    Button("检查服务地址") { state.tab = .account }
                }
            }
            .buttonStyle(.bordered)
            .font(.footnote)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 15))
        .overlay(RoundedRectangle(cornerRadius: 15).strokeBorder(Theme.line))
    }

    private func bubble(_ message: AppState.Message) -> some View {
        VStack(alignment: message.isUser ? .trailing : .leading, spacing: 9) {
            if !message.isUser && !message.text.isEmpty {
                HStack(spacing: 6) {
                    OmiBrandImage().frame(width: 25, height: 25).clipShape(Circle())
                    Text("欧米").font(.caption.weight(.semibold)).foregroundStyle(Theme.muted)
                }
            }
            if let image = message.image, !image.isEmpty {
                ProductImage(url: state.api.assetURL(image))
                    .frame(width: 156, height: 120)
                    .clipShape(RoundedRectangle(cornerRadius: 16))
            }
            if !message.text.isEmpty {
                VStack(alignment: .leading, spacing: 9) {
                    let text = message.isUser ? message.text : message.text.replacingOccurrences(
                        of: #"(?m)^[ \t]*[-*] "#, with: "• ", options: .regularExpression
                    )
                    let markdown = try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
                    Text(message.isUser ? AttributedString(text) : markdown ?? AttributedString(text))
                        .textSelection(.enabled)
                        .foregroundStyle(message.isUser ? .white : Theme.ink)
                    if !message.isUser && (!state.requestInProgress || message.id != state.messages.last?.id) {
                        let speaking = speakingMessage == message.id
                        Button(speaking ? "停止朗读" : "朗读", systemImage: speaking ? "stop.fill" : "speaker.wave.2") {
                            speak(message)
                        }
                        .buttonStyle(.borderless)
                        .font(.footnote)
                        .foregroundStyle(Theme.muted)
                    }
                }
                    .padding(.horizontal, 13)
                    .padding(.vertical, 10)
                    .background {
                        if message.isUser {
                            RoundedRectangle(cornerRadius: 16).fill(LinearGradient(
                                colors: [Theme.accent, Color(red: 0.33, green: 0.63, blue: 0.88)],
                                startPoint: .leading, endPoint: .trailing
                            ))
                        } else {
                            RoundedRectangle(cornerRadius: 16).fill(Theme.surface)
                                .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Theme.line))
                        }
                    }
                    .padding(message.isUser ? .leading : .trailing, 22)
            }
            if let card = message.card { shopCard(card) }
            if let comparison = message.comparison {
                VStack(alignment: .leading, spacing: 12) {
                    Text("同类商品对比").font(.headline)
                    Text(comparison.verdict.text)
                    ForEach(comparison.verdict.reasons.indices, id: \.self) { index in
                        Text("• \(comparison.verdict.reasons[index])").font(.footnote)
                    }
                    ForEach([comparison.target] + comparison.alternatives) { product in
                        analysisCard(product, dimensions: comparison.dimensions)
                    }
                }
            } else if let focus = message.focus {
                analysisCard(focus)
                Button("与同类横向对比", systemImage: "square.split.2x1") {
                    state.ask(productID: focus.id, title: focus.title, compare: true)
                }
                .buttonStyle(.bordered)
                .disabled(state.requestInProgress)
            } else if !message.products.isEmpty {
                ChatProductResults(products: message.products, decisions: message.decisions) { product in
                    let previous = state.messages.prefix(while: { $0.id != message.id })
                    selectedProduct = ProductDestination(id: product.id, query: previous.last(where: \.isUser)?.text ?? "")
                }
            }
            ForEach(message.clarification.indices, id: \.self) { index in
                let option = message.clarification[index]
                if let label = option.label ?? option.value, !label.isEmpty {
                    Button(label) { send(option.value ?? label) }
                        .buttonStyle(.bordered).disabled(state.requestInProgress)
                }
            }
            ForEach(Array(message.actions.enumerated()), id: \.offset) { _, action in
                if !(action.type == "sku_selection" && message.card?.kind == "sku_picker"),
                   !(action.type == "cart_payment_review" && message.card?.kind == "product_payment" && action.paymentOrder == message.card?.payload.orderId) {
                    actionButton(action)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: message.isUser ? .trailing : .leading)
        .accessibilityIdentifier(message.isUser ? "user-message" : "assistant-message")
    }

    private func analysisCard(_ product: ProductAnalysis, dimensions: [String] = []) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Button { selectedProduct = ProductDestination(id: product.id) } label: {
                HStack {
                    ProductImage(url: state.api.assetURL(product.imageUrl)).frame(width: 60, height: 60)
                    VStack(alignment: .leading) {
                        Text(product.title).font(.subheadline.bold())
                        if let price = product.price { Text(Theme.price(price)).foregroundStyle(Theme.priceColor) }
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                }
            }
            .buttonStyle(.plain)
            ForEach(dimensions, id: \.self) { name in
                if let value = product.attributes?[name] { LabeledContent(name, value: value).font(.footnote) }
            }
            if let suitable = product.suitableFor, !suitable.isEmpty {
                Text(suitable).font(.footnote).foregroundStyle(Theme.muted)
            }
            if let highlights = product.highlights, !highlights.isEmpty {
                Label(highlights.joined(separator: " · "), systemImage: "checkmark.circle").font(.footnote)
            }
            if let cautions = product.cautions, !cautions.isEmpty {
                Label(cautions.joined(separator: " · "), systemImage: "exclamationmark.circle").font(.footnote)
            }
        }
        .padding(12)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private func speak(_ message: AppState.Message) {
        let wasSpeaking = speakingMessage == message.id
        stopSpeech()
        guard !wasSpeaking else { return }
        speakingMessage = message.id
        speechTask = Task {
            defer { if !Task.isCancelled { stopSpeech() } }
            do {
                let client = try await state.authorizedAPI()
                let audio = try await client.speechAudio(for: String(message.text.prefix(300)))
                try Task.checkCancellation()
                let player = try AVAudioPlayer(data: audio)
                #if os(iOS)
                try AVAudioSession.sharedInstance().setCategory(.playback)
                try AVAudioSession.sharedInstance().setActive(true)
                #endif
                speechPlayer = player
                guard player.play() else { throw APIError.server("欧米暂时无法朗读这条回复。") }
                while player.isPlaying { try await Task.sleep(for: .milliseconds(200)) }
            } catch {
                if !Task.isCancelled { state.present(error) }
            }
        }
    }

    private func stopSpeech() {
        speechTask?.cancel()
        speechTask = nil
        if let speechPlayer {
            speechPlayer.stop()
            #if os(iOS)
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            #endif
        }
        speechPlayer = nil
        speakingMessage = nil
    }

    @ViewBuilder private func shopCard(_ card: ShopCard) -> some View {
        if card.kind == "sku_picker", let options = card.payload.skus,
           let selectionID = card.payload.selectionId {
            VStack(alignment: .leading, spacing: 8) {
                Text(card.payload.title ?? "选择规格").font(.headline)
                ForEach(options) { option in
                    let chosen = state.selectedSKUs[selectionID]
                    Button {
                        state.choose(option, from: card)
                    } label: {
                        HStack {
                            Text(option.label)
                            Spacer()
                            if let price = option.price { Text(Theme.price(price)).monospacedDigit() }
                            if chosen == option.id { Image(systemName: "checkmark.circle.fill") }
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(chosen != nil || option.selectionOption == nil || state.requestInProgress)
                }
            }
            .padding(12)
            .background(Theme.accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 16))
        } else {
            ChatCheckoutCard(card: card, showOrders: { orders = true })
        }
    }

    @ViewBuilder private func actionButton(_ action: ChatAction) -> some View {
        if let label = action.label {
            if action.type == "confirm_shop_action", let confirmation = action.confirmation {
                Button(label) { confirm(confirmation) }.buttonStyle(.borderedProminent)
                    .disabled(pendingConfirmations.contains(confirmation))
            } else if action.type == "cart_payment_handoff" {
                Button(label) {
                    if let url = OmniCartAPI.alipayCheckoutURL(action.checkoutUrl) { openURL(url) }
                    else { state.notice = "支付链接无效，请从购物车重试。" }
                }.buttonStyle(.bordered)
            } else if action.type == "payment_status_option", let id = action.orderId {
                Button(label) { state.send(.init(text: label, paymentOrderID: id)) }
                    .buttonStyle(.bordered).disabled(state.requestInProgress)
            } else if action.type == "sku_selection", let id = action.selectionId, let option = action.selectionOption {
                Button(label) { state.send(.init(text: label, selectionID: id, selectionOption: option)) }
                    .buttonStyle(.bordered).disabled(state.requestInProgress)
            } else if let id = action.paymentOrder {
                Button(label) { state.openPayment(id) }.buttonStyle(.bordered)
            } else if action.type == "login" || action.route == "login" {
                Button(label) { state.tab = .account }.buttonStyle(.bordered)
            } else if action.type == "address_form" || ["address", "/address", "addresses"].contains(action.route ?? "") {
                Button(label) { address = true }.buttonStyle(.bordered)
            } else if ["orders", "/orders"].contains(action.route ?? "") {
                Button(label) { orders = true }.buttonStyle(.bordered)
            } else if action.route == "reports" || action.route == "/reports" {
                Button(label) { state.tab = .reports }.buttonStyle(.bordered)
            } else if action.route == "cart" || action.route == "/cart" {
                Button(label) { state.tab = .cart }.buttonStyle(.bordered)
            } else if action.type == "cart_qty", let id = action.cartItemId,
                      let quantity = action.quantity, (1...99).contains(quantity) {
                Button(label) { updateCart { try await state.editCartItem(id, quantity: quantity) } }
                    .buttonStyle(.bordered).disabled(updatingCart)
            } else if action.type == "cart_remove", let id = action.cartItemId {
                Button(label, role: .destructive) { updateCart { try await state.editCartItem(id, remove: true) } }
                    .buttonStyle(.bordered).disabled(updatingCart)
            } else if action.type == "sku_reselect" {
                Button(label) { state.tab = .cart }.buttonStyle(.bordered)
            } else if action.type == "sku_option", let id = action.productId {
                Button(label) {
                    updateCart {
                        try await state.add(productID: id, sku: action.skuId, quantity: action.quantity ?? 1,
                                            selectionID: action.selectionId ?? "legacy")
                    }
                }
                .buttonStyle(.bordered).disabled(updatingCart)
            } else if ["quick_reply", "sku_option"].contains(action.type), action.route == nil {
                Button(label) { send(label) }.buttonStyle(.bordered).disabled(state.requestInProgress)
            }
        }
    }

    private func updateCart(_ operation: @escaping () async throws -> Void) {
        guard state.user != nil else { state.tab = .account; return }
        guard !updatingCart else { return }
        updatingCart = true
        Task {
            defer { updatingCart = false }
            do { try await operation() }
            catch { state.present(error) }
        }
    }

    private func confirm(_ confirmation: String) {
        guard pendingConfirmations.insert(confirmation).inserted else { return }
        Task {
            defer { pendingConfirmations.remove(confirmation) }
            do { try await state.confirmShoppingAction(confirmation) }
            catch { state.present(error) }
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            if attachment != nil || preparingPhoto {
                HStack {
                    Label(preparingPhoto ? "正在准备图片" : "已附加图片", systemImage: "photo")
                    Spacer()
                    Button("移除", systemImage: "xmark.circle") { attachment = nil; photo = nil }
                        .labelStyle(.iconOnly)
                }
                .font(.footnote)
            }
            HStack(alignment: .center, spacing: 3) {
                Button { showImageSource = true } label: {
                    Image(systemName: "photo.badge.plus").font(.title3).frame(width: 38, height: 44)
                        .accessibilityLabel("相册或拍照")
                }
                .disabled(state.requestInProgress)
                Button { voice = true } label: {
                    Image(systemName: "mic").font(.title3).frame(width: 34, height: 44)
                        .accessibilityLabel("语音输入")
                }
                .disabled(state.requestInProgress)
                TextField("和欧米说说你想买点什么～", text: $draft, axis: .vertical)
                    .font(.subheadline)
                    .foregroundStyle(Theme.ink)
                    .lineLimit(1...4)
                    .padding(.vertical, 8)
                    .focused($focused)
                    .accessibilityIdentifier("chat-input")
                if state.requestInProgress {
                    Button { state.stopChat() } label: {
                        Image(systemName: "stop.fill").font(.caption.bold())
                            .frame(width: 36, height: 36)
                            .foregroundStyle(.white)
                            .background(Theme.accent, in: Circle())
                            .accessibilityLabel("停止生成")
                    }
                } else {
                    let canSend = !preparingPhoto && (!draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || attachment != nil)
                    Button { send(draft) } label: {
                        Image(systemName: "arrow.up").font(.subheadline.bold())
                            .frame(width: 36, height: 36)
                            .foregroundStyle(canSend ? .white : Theme.muted)
                            .background(canSend ? Theme.accent : Theme.line, in: Circle())
                            .accessibilityLabel("发送消息")
                    }
                    .disabled(!canSend)
                }
            }
            .buttonStyle(.plain)
            .foregroundStyle(Theme.muted)
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 19))
            .overlay(RoundedRectangle(cornerRadius: 19).strokeBorder(Theme.line))
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 8)
        .frame(maxWidth: 680)
        .frame(maxWidth: .infinity)
        .background(Theme.page.opacity(0.96))
    }

    private func send(_ input: String) {
        guard !state.requestInProgress else { return }
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty || attachment != nil else { return }
        state.send(.init(text: text), imageData: attachment)
        draft = ""
        attachment = nil
        photo = nil
        focused = false
    }

    #if os(iOS)
    private func attachCameraPhoto(_ image: UIImage) {
        photo = nil
        do {
            guard let data = image.jpegData(compressionQuality: 0.9) else {
                throw APIError.server("无法读取相机照片。")
            }
            attachment = try resizedJPEG(data)
        } catch {
            state.present(error)
        }
    }
    #endif

    private func preparePhoto() async {
        guard let photo else { preparingPhoto = false; return }
        preparingPhoto = true
        defer { if self.photo == photo { preparingPhoto = false } }
        do {
            guard let data = try await photo.loadTransferable(type: Data.self) else {
                throw APIError.server("无法读取所选图片。")
            }
            let jpeg = try await Task.detached { try resizedJPEG(data) }.value
            guard !Task.isCancelled, self.photo == photo else { return }
            attachment = jpeg
        } catch {
            guard !Task.isCancelled, self.photo == photo else { return }
            attachment = nil
            state.present(error)
        }
    }
}

#if os(iOS)
private struct CameraPicker: UIViewControllerRepresentable {
    let onCapture: (UIImage?) -> Void

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let controller = UIImagePickerController()
        controller.sourceType = .camera
        controller.delegate = context.coordinator
        return controller
    }

    func updateUIViewController(_ controller: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator {
        Coordinator(onCapture: onCapture)
    }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let onCapture: (UIImage?) -> Void

        init(onCapture: @escaping (UIImage?) -> Void) {
            self.onCapture = onCapture
        }

        func imagePickerController(
            _ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]
        ) {
            onCapture(info[.originalImage] as? UIImage)
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            onCapture(nil)
        }
    }
}
#endif

private func resizedJPEG(_ data: Data) throws -> Data {
    let options: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceThumbnailMaxPixelSize: 1800,
        kCGImageSourceCreateThumbnailWithTransform: true
    ]
    guard let source = CGImageSourceCreateWithData(data as CFData, nil),
          let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
          let output = CFDataCreateMutable(nil, 0),
          let destination = CGImageDestinationCreateWithData(output, UTType.jpeg.identifier as CFString, 1, nil) else {
        throw APIError.server("无法转换所选图片。")
    }
    CGImageDestinationAddImage(destination, image, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
    guard CGImageDestinationFinalize(destination) else { throw APIError.server("无法保存图片。") }
    return output as Data
}

private struct ChatProductResults: View {
    @Environment(AppState.self) private var state
    @State private var expanded = false
    @State private var visibleIndex: Int? = 0
    @State private var adding = false
    let products: [Product]
    let decisions: [ProductDecision]
    let openProduct: (Product) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                Text("\(products.count) 款商品").foregroundStyle(Theme.muted)
                Spacer()
                if !expanded && products.count > 1 {
                    Button("上一款商品", systemImage: "chevron.left") { move(by: -1) }
                        .labelStyle(.iconOnly).disabled((visibleIndex ?? 0) == 0)
                    Button("下一款商品", systemImage: "chevron.right") { move(by: 1) }
                        .labelStyle(.iconOnly).disabled((visibleIndex ?? 0) >= products.count - 1)
                }
                if products.count > 1 {
                    Button(expanded ? "收起" : "查看全部", systemImage: expanded ? "chevron.up" : "chevron.down") {
                        expanded.toggle()
                    }
                }
            }
            .font(.footnote)
            .buttonStyle(.borderless)

            if expanded {
                LazyVStack(spacing: 10) {
                    ForEach(Array(products.enumerated()), id: \.element.id) { index, product in
                        card(product, index: index)
                    }
                }
            } else {
                ScrollView(.horizontal) {
                    LazyHStack(alignment: .top, spacing: 10) {
                        ForEach(Array(products.enumerated()), id: \.element.id) { index, product in
                            card(product, index: index)
                                .containerRelativeFrame(.horizontal) { width, _ in min(330, width * 0.85) }
                                .id(index)
                        }
                    }
                    .scrollTargetLayout()
                }
                .scrollIndicators(.hidden)
                .scrollTargetBehavior(.viewAligned)
                .scrollPosition(id: $visibleIndex)
            }
        }
    }

    private func move(by offset: Int) {
        withAnimation { visibleIndex = min(max(0, (visibleIndex ?? 0) + offset), products.count - 1) }
    }

    private func card(_ product: Product, index: Int) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Button { openProduct(product) } label: {
                ProductTile(product: product)
                    .overlay(alignment: .topLeading) {
                        if products.count > 1 {
                            Text("第 \(index + 1) 款")
                                .font(.caption2.weight(.semibold)).foregroundStyle(.white)
                                .padding(5).background(.black.opacity(0.75), in: RoundedRectangle(cornerRadius: 6))
                                .padding(14).accessibilityHidden(true)
                        }
                    }
            }
            .buttonStyle(.plain)
            if expanded, let decision = decisions.first(where: { $0.productId == product.id }) {
                if let reason = decision.recommendationReason, !reason.isEmpty {
                    Text(reason).font(.footnote).foregroundStyle(Theme.muted).padding(.horizontal, 5)
                }
                if let signal = decision.positiveSignal ?? decision.riskFactors?.first, !signal.isEmpty {
                    Text(signal).font(.footnote).foregroundStyle(Theme.muted).padding(.horizontal, 5)
                }
            }
            HStack {
                Spacer()
                Button("问欧米", systemImage: "bubble.left") { state.ask(productID: product.id, title: product.title) }
                    .disabled(state.requestInProgress)
                Button("加入购物车", systemImage: "plus") { add(product) }
                    .labelStyle(.iconOnly)
                    .disabled(adding)
            }
            .buttonStyle(.bordered)
            .font(.footnote)
        }
        .padding(5)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private func add(_ product: Product) {
        guard state.user != nil else {
            state.tab = .account
            return
        }
        guard !adding else { return }
        adding = true
        Task {
            defer { adding = false }
            do { try await state.add(product, sku: nil, quantity: 1) }
            catch { state.present(error) }
        }
    }
}

private struct ChatCheckoutCard: View {
    @Environment(AppState.self) private var state
    let card: ShopCard
    let showOrders: () -> Void

    var body: some View {
        let payload = card.payload
        switch card.kind {
        case "cart_summary":
            ChatCartSummary(payload: payload)
        case "order_preview", "order_created":
            let created = card.kind == "order_created"
            GroupBox(created ? "订单已创建" : "订单预览") {
                VStack(alignment: .leading, spacing: 8) {
                    if created, let id = payload.orderId { LabeledContent("订单号", value: id) }
                    ForEach(Array((payload.items ?? []).enumerated()), id: \.offset) { _, item in
                        LabeledContent("\(item.title) × \(item.quantity)", value: Theme.price(item.price * Double(item.quantity)))
                    }
                    if let total = payload.total { LabeledContent("合计", value: Theme.price(total)).bold() }
                    if !created {
                        if payload.hasAddress == true, let address = payload.address {
                            Text([address.name, address.phone, address.formatted].compactMap { $0 }.joined(separator: " "))
                                .foregroundStyle(.secondary).accessibilityLabel("收货地址")
                        } else {
                            Text("尚未填写收货地址").foregroundStyle(.secondary)
                        }
                    }
                    if let eta = payload.eta, !eta.isEmpty { Text("预计\(eta)").foregroundStyle(.secondary) }
                    if created { Button("查看我的订单", action: showOrders).buttonStyle(.bordered) }
                }
                .font(.subheadline)
            }
        case "product_payment":
            if let id = payload.orderId {
                GroupBox("单品支付宝支付") {
                    VStack(alignment: .leading, spacing: 8) {
                        if let item = payload.item {
                            HStack {
                                ProductImage(url: state.api.assetURL(item.imageUrl)).frame(width: 44, height: 44)
                                VStack(alignment: .leading) {
                                    Text(item.title).font(.subheadline.bold())
                                    Text([item.skuLabel, "\(item.quantity) 件"].compactMap { $0 }.joined(separator: " · "))
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                        if let amount = payload.amountFen {
                            LabeledContent("订单金额", value: Theme.price(Double(amount) / 100))
                        }
                        if payload.mode == "sandbox" || payload.mode == "demo" {
                            Text(payload.mode == "sandbox" ? "支付宝沙箱 · 无实际扣款" : "本地演示 · 无实际扣款")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Button("核对并支付", systemImage: "creditcard") { state.openPayment(id) }
                            .buttonStyle(.borderedProminent)
                    }
                }
            }
        default:
            EmptyView()
        }
    }
}

private struct ChatCartSummary: View {
    @Environment(AppState.self) private var state
    @State private var current: Cart?
    @State private var busy = false
    let payload: ShopCard.Payload

    var body: some View {
        GroupBox("购物车摘要") {
            VStack(alignment: .leading, spacing: 8) {
                if let current {
                    ForEach(current.items) { item in
                        let original = payload.items?.first { $0.cartItemId == item.id }
                        row(id: item.id, title: item.title, sku: item.skuLabel, price: item.price,
                            quantity: item.quantity, image: item.imageUrl, hasVariants: (original?.skus?.count ?? 0) > 1)
                    }
                } else {
                    ForEach(Array((payload.items ?? []).enumerated()), id: \.offset) { _, item in
                        row(id: item.cartItemId, title: item.title, sku: item.skuLabel, price: item.price,
                            quantity: item.quantity, image: item.imageUrl, hasVariants: (item.skus?.count ?? 0) > 1)
                    }
                }
                let count = current?.items.reduce(0) { $0 + $1.quantity } ?? payload.count ?? 0
                LabeledContent("共 \(count) 件", value: Theme.price(current?.totalPrice ?? payload.total ?? 0))
                    .font(.subheadline.bold())
                Button("打开购物车") { state.tab = .cart }.buttonStyle(.bordered)
            }
        }
    }

    private func row(id: String?, title: String, sku: String?, price: Double, quantity: Int, image: String?, hasVariants: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                ProductImage(url: state.api.assetURL(image)).frame(width: 42, height: 42)
                VStack(alignment: .leading) {
                    Text(title).font(.subheadline.bold())
                    Text([sku, Theme.price(price)].compactMap { $0 }.joined(separator: " · "))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            if let id, !id.isEmpty, state.user != nil {
                HStack {
                    Button("减少数量", systemImage: "minus.circle") { edit(id, quantity: quantity - 1) }
                        .labelStyle(.iconOnly).disabled(quantity <= 1)
                    Text("\(quantity)").monospacedDigit()
                    Button("增加数量", systemImage: "plus.circle") { edit(id, quantity: quantity + 1) }
                        .labelStyle(.iconOnly).disabled(quantity >= 99)
                    Spacer()
                    if hasVariants {
                        Button("重选规格") { state.tab = .cart }
                    }
                    Button("删除商品", systemImage: "trash", role: .destructive) { edit(id, remove: true) }
                        .labelStyle(.iconOnly)
                }
                .font(.footnote).buttonStyle(.borderless).disabled(busy)
            }
        }
        .padding(.vertical, 4)
    }

    private func edit(_ id: String, quantity: Int? = nil, remove: Bool = false) {
        guard !busy else { return }
        let api = state.api
        busy = true
        Task {
            defer { busy = false }
            do {
                try await state.editCartItem(id, quantity: quantity, remove: remove)
                let cart: Cart = try await api.request(["api", "cart"])
                if api.baseURL == state.baseURL, api.token == state.api.token { current = cart }
            } catch { state.present(error) }
        }
    }
}

private struct HistoryView: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var conversations: [Conversation]?
    @State private var failure: String?
    @State private var opening = false
    @State private var deletion: Conversation?

    var body: some View {
        NavigationStack {
            Group {
                if let failure { ScreenError(text: failure) { Task { await load() } } }
                else if let conversations {
                    if conversations.isEmpty {
                        ContentUnavailableView("还没有历史对话", systemImage: "bubble.left")
                    } else {
                        List(conversations) { thread in
                            Button {
                                opening = true
                                Task {
                                    defer { opening = false }
                                    do { try await state.load(thread); dismiss() }
                                    catch { state.present(error) }
                                }
                            } label: {
                                VStack(alignment: .leading) {
                                    Text(thread.title.flatMap { $0.isEmpty ? nil : $0 } ?? "欧米对话").font(.headline)
                                    if let text = thread.lastMessage { Text(text).lineLimit(1).foregroundStyle(.secondary) }
                                }
                            }
                            .swipeActions(allowsFullSwipe: false) {
                                Button("删除", role: .destructive) { deletion = thread }
                            }
                        }
                        .disabled(opening)
                    }
                } else { ProgressView() }
            }
            .navigationTitle("对话历史")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } } }
            .confirmationDialog("删除这条对话？", isPresented: Binding(
                get: { deletion != nil }, set: { if !$0 { deletion = nil } }
            ), titleVisibility: .visible) {
                if let deletion {
                    Button("删除对话", role: .destructive) { remove(deletion) }
                }
            }
            .task { await load() }
        }
    }

    private func remove(_ conversation: Conversation) {
        guard !opening else { return }
        opening = true
        Task {
            defer { opening = false }
            do {
                try await state.deleteConversation(conversation)
                conversations?.removeAll { $0.id == conversation.id }
            } catch { state.present(error) }
        }
    }

    private func load() async {
        failure = nil
        do {
            let response: Response = try await state.api.request(["api", "conversations"])
            conversations = response.conversations
        } catch {
            if !Task.isCancelled { failure = error.localizedDescription }
        }
    }

    private struct Response: Decodable { let conversations: [Conversation] }
}

private struct VoiceView: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var recorder: AVAudioRecorder?
    @State private var busy = false
    @State private var error: String?
    @State private var captureTask: Task<Void, Never>?
    let onText: (String) -> Void

    var body: some View {
        NavigationStack {
            VStack(spacing: 18) {
                Image(systemName: "waveform.circle").font(.system(size: 64)).foregroundStyle(Theme.accent)
                if let error { Text(error).foregroundStyle(.secondary).multilineTextAlignment(.center) }
                if busy { ProgressView() }
                Button(recorder == nil ? "开始录音" : "结束并转写") {
                    captureTask = Task { if let recorder { await transcribe(recorder) } else { await record() } }
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy)
                Text("转写结果会填入消息框。").font(.footnote).foregroundStyle(.secondary)
            }
            .padding(30)
            .navigationTitle("语音输入")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } } }
        }
        .presentationDetents([.medium])
        .onDisappear {
            captureTask?.cancel()
            if let recorder { cleanup(recorder) }
        }
    }

    private func record() async {
        busy = true
        error = nil
        defer { busy = false }
        do {
            #if os(iOS)
            let allowed = await AVAudioApplication.requestRecordPermission()
            #else
            let allowed = await AVCaptureDevice.requestAccess(for: .audio)
            #endif
            try Task.checkCancellation()
            guard allowed else { throw APIError.server("请在系统设置中允许欧米使用麦克风。") }
            #if os(iOS)
            try AVAudioSession.sharedInstance().setCategory(.record, mode: .default)
            try AVAudioSession.sharedInstance().setActive(true)
            #endif
            let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).m4a")
            let audio = try AVAudioRecorder(url: file, settings: [
                AVFormatIDKey: kAudioFormatMPEG4AAC,
                AVSampleRateKey: 16_000, AVNumberOfChannelsKey: 1, AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue
            ])
            guard audio.record(forDuration: 60) else {
                cleanup(audio)
                throw APIError.server("无法开始录音。")
            }
            recorder = audio
        } catch {
            #if os(iOS)
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            #endif
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func transcribe(_ recorder: AVAudioRecorder) async {
        busy = true
        error = nil
        recorder.stop()
        self.recorder = nil
        defer { cleanup(recorder); busy = false }
        do {
            let data = try Data(contentsOf: recorder.url)
            let response: Transcript = try await state.api.upload(
                ["api", "voice", "transcribe"], field: "audio", filename: "recording.m4a",
                mimeType: "audio/mp4", data: data
            )
            try Task.checkCancellation()
            guard !response.text.isEmpty else { throw APIError.server("没有识别到语音，请重试。") }
            onText(response.text)
            dismiss()
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func cleanup(_ recording: AVAudioRecorder) {
        recording.stop()
        try? FileManager.default.removeItem(at: recording.url)
        #if os(iOS)
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        #endif
    }

    private struct Transcript: Decodable { let text: String }
}

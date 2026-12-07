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
    @State private var draft = ""
    @State private var attachment: Data?
    @State private var photo: PhotosPickerItem?
    @State private var preparingPhoto = false
    @State private var showImageSource = false
    @State private var showPhotoLibrary = false
    @State private var history = false
    @State private var voice = false
    @State private var address = false
    @State private var reports = false
    @State private var selectedProduct: Product?
    #if os(iOS)
    @State private var showCamera = false
    #endif
    @FocusState private var focused: Bool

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
                    .onChange(of: state.requestInProgress) { _, running in
                        if !running { scroll.scrollTo("bottom") }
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
            .sheet(isPresented: $reports) { NavigationStack { ReportsView() } }
            .sheet(item: $selectedProduct) { product in
                NavigationStack { ProductDetailView(productID: product.id) }
            }
            .onChange(of: state.baseURL) { _, _ in draft = ""; attachment = nil; photo = nil }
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
                let markdown = try? AttributedString(markdown: message.text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
                Text(message.isUser ? AttributedString(message.text) : markdown ?? AttributedString(message.text))
                    .textSelection(.enabled)
                    .foregroundStyle(Theme.ink)
                    .padding(.horizontal, 13)
                    .padding(.vertical, 10)
                    .background(message.isUser ? Theme.softBlue : Theme.surface, in: RoundedRectangle(cornerRadius: 16))
                    .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(message.isUser ? .clear : Theme.line))
                    .padding(message.isUser ? .leading : .trailing, 22)
            }
            if !message.products.isEmpty {
                ScrollView(.horizontal) {
                    HStack(alignment: .top) {
                        ForEach(message.products) { product in
                            Button { selectedProduct = product } label: {
                                ProductTile(product: product).frame(width: 155)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .scrollIndicators(.hidden)
            }
            if let card = message.card { shopCard(card) }
            ForEach(Array(message.actions.enumerated()), id: \.offset) { _, action in
                if action.type != "sku_selection", action.paymentOrder != message.card?.payload.orderId || action.paymentOrder == nil {
                    actionButton(action)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: message.isUser ? .trailing : .leading)
        .accessibilityIdentifier(message.isUser ? "user-message" : "assistant-message")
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
        } else if let id = card.payload.orderId {
            Button {
                state.openPayment(id)
            } label: {
                Label(card.payload.amountFen.map { "核对订单 · \(Theme.price(Double($0) / 100))" } ?? "核对订单",
                      systemImage: "creditcard")
            }
            .buttonStyle(.bordered)
        }
    }

    @ViewBuilder private func actionButton(_ action: ChatAction) -> some View {
        if let label = action.label {
            if let id = action.paymentOrder {
                Button(label) { state.openPayment(id) }.buttonStyle(.bordered)
            } else if action.type == "login" || action.route == "login" {
                Button(label) { state.tab = .account }.buttonStyle(.bordered)
            } else if action.type == "address_form" || action.route == "addresses" {
                Button(label) { address = true }.buttonStyle(.bordered)
            } else if action.route == "reports" || action.route == "/reports" {
                Button(label) { reports = true }.buttonStyle(.bordered)
            } else if action.route == "cart" || action.route == "/cart" {
                Button(label) { state.tab = .cart }.buttonStyle(.bordered)
            } else if action.type == "quick_reply", action.route == nil {
                Button(label) { send(label) }.buttonStyle(.bordered).disabled(state.requestInProgress)
            }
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

private struct HistoryView: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var conversations: [Conversation]?
    @State private var failure: String?
    @State private var opening = false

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
                        }
                        .disabled(opening)
                    }
                } else { ProgressView() }
            }
            .navigationTitle("对话历史")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("关闭") { dismiss() } } }
            .task { await load() }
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

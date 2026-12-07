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
    @State private var history = false
    @State private var voice = false
    @State private var address = false
    @State private var reports = false
    @State private var selectedProduct: Product?
    #if os(iOS)
    @State private var showCamera = false
    #endif
    @FocusState private var focused: Bool

    var body: some View {
        NavigationStack {
            ScrollViewReader { scroll in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 18) {
                        if state.messages.isEmpty { welcome }
                        ForEach(state.messages) { bubble($0) }
                        if state.requestInProgress {
                            Label(state.stage, systemImage: "ellipsis.bubble")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                                .accessibilityIdentifier("chat-stage")
                        }
                        if let turn = state.failedTurn {
                            Button("重试这条消息", systemImage: "arrow.clockwise") {
                                state.send(turn, retry: true)
                            }
                            .buttonStyle(.bordered)
                        }
                        Color.clear.frame(height: 1).id("bottom")
                    }
                    .padding()
                    .frame(maxWidth: 740)
                    .frame(maxWidth: .infinity)
                }
                .defaultScrollAnchor(.bottom)
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: state.messages.count) { _, _ in
                    withAnimation(.easeOut(duration: 0.2)) { scroll.scrollTo("bottom") }
                }
                .onChange(of: state.requestInProgress) { _, running in
                    if !running { scroll.scrollTo("bottom") }
                }
                .safeAreaInset(edge: .bottom, spacing: 0) { composer }
            }
            .navigationTitle("欧米导购")
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        Button("新对话", systemImage: "square.and.pencil") { state.resetChat() }
                        Button("对话历史", systemImage: "clock.arrow.circlepath") { history = true }
                            .disabled(state.user == nil)
                    } label: {
                        Image(systemName: "ellipsis.circle").accessibilityLabel("对话选项")
                    }
                }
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

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 16) {
            Image(systemName: "sparkle.magnifyingglass")
                .font(.system(size: 36, weight: .medium))
                .foregroundStyle(Theme.accent)
                .accessibilityHidden(true)
            Text("今天想挑什么？").font(.largeTitle.bold())
            Text("说说你的预算和用途，也可以发一张商品照片。").foregroundStyle(.secondary)
            ForEach(["想买 300 元以内的无线耳机，通勤用", "推荐适合上班带的保温杯", "帮我看看适合敏感肌的面霜"], id: \.self) { sample in
                Button {
                    send(sample)
                } label: {
                    HStack {
                        Text(sample).multilineTextAlignment(.leading)
                        Spacer()
                        Image(systemName: "arrow.up.left").font(.caption)
                    }
                }
                .buttonStyle(.bordered)
            }
        }
        .padding(22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 24))
    }

    private func bubble(_ message: AppState.Message) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            if let image = message.image, !image.isEmpty {
                ProductImage(url: state.api.assetURL(image))
                    .frame(width: 156, height: 120)
                    .clipShape(RoundedRectangle(cornerRadius: 16))
            }
            if !message.text.isEmpty {
                let markdown = try? AttributedString(markdown: message.text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
                Text(message.isUser ? AttributedString(message.text) : markdown ?? AttributedString(message.text))
                    .textSelection(.enabled)
                    .padding(12)
                    .background(message.isUser ? Theme.accent.opacity(0.13) : Color.secondary.opacity(0.08),
                                in: RoundedRectangle(cornerRadius: 16))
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
            HStack(alignment: .center, spacing: 12) {
                PhotosPicker(selection: $photo, matching: .images) {
                    Image(systemName: "photo").font(.title3).accessibilityLabel("从相册选择图片")
                }
                .disabled(state.requestInProgress)
                #if os(iOS)
                if UIImagePickerController.isSourceTypeAvailable(.camera) {
                    Button { showCamera = true } label: {
                        Image(systemName: "camera").font(.title3).accessibilityLabel("拍摄商品照片")
                    }
                    .disabled(state.requestInProgress)
                }
                #endif
                Button { voice = true } label: {
                    Image(systemName: "mic").font(.title3).accessibilityLabel("语音输入")
                }
                .disabled(state.requestInProgress)
                TextField("问欧米", text: $draft, axis: .vertical)
                    .lineLimit(1...4)
                    .padding(9)
                    .background(.quaternary.opacity(0.45), in: RoundedRectangle(cornerRadius: 12))
                    .focused($focused)
                    .accessibilityIdentifier("chat-input")
                if state.requestInProgress {
                    Button { state.stopChat() } label: {
                        Image(systemName: "stop.circle.fill").font(.title).accessibilityLabel("停止生成")
                    }
                } else {
                    Button { send(draft) } label: {
                        Image(systemName: "arrow.up.circle.fill").font(.title).accessibilityLabel("发送消息")
                    }
                    .disabled(preparingPhoto || (draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && attachment == nil))
                }
            }
            .buttonStyle(.plain)
            .foregroundStyle(Theme.accent)
        }
        .padding(.horizontal)
        .padding(.vertical, 10)
        .background(.regularMaterial)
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

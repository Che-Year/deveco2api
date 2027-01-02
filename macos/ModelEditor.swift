import SwiftUI

/// 模型下拉按钮（对齐 Windows PR #3 的修复）：常显、固定大小、居中圆角箭头。
/// - 启动后还没「刷新上游模型」时，菜单里只有当前模型一项（空则显示禁用占位项）；
/// - 刷新成功后菜单换成上游模型列表，所选模型走 selectModel（保存 config.toml + 运行中则重启）。
/// - 下拉是即时弹出，所以入口在 availableModels 为空时也始终可用。
struct ModelPickerButton: View {
    @ObservedObject var controller: ProxyController
    @State private var isHovering = false
    @State private var isPressed = false

    private enum Palette {
        static let normalFill = Color(nsColor: .controlBackgroundColor)
        static let normalStroke = Color(nsColor: .separatorColor)
        static let hoverFill = Color.accentColor.opacity(0.14)
        static let pressedFill = Color.accentColor.opacity(0.24)
    }

    var body: some View {
        Menu {
            menuContent
        } label: {
            Image(systemName: "chevron.down")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(isHovering || isPressed ? Color.accentColor : Color.secondary)
                .frame(width: 40, height: 30)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(currentFill)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .stroke(currentStroke, lineWidth: 1)
                )
                .contentShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                .onHover { hovering in
                    isHovering = hovering
                }
                .simultaneousGesture(
                    DragGesture(minimumDistance: 0)
                        .onChanged { _ in isPressed = true }
                        .onEnded { _ in isPressed = false }
                )
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("选择上游模型")
        .accessibilityLabel("选择上游模型")
        .accessibilityIdentifier("model-picker-button")
    }

    private var currentFill: Color {
        if isPressed { return Palette.pressedFill }
        if isHovering { return Palette.hoverFill }
        return Palette.normalFill
    }

    private var currentStroke: Color {
        if isPressed || isHovering { return Color.accentColor.opacity(0.55) }
        return Palette.normalStroke
    }

    @ViewBuilder
    private var menuContent: some View {
        if controller.availableModels.isEmpty {
            let current = controller.settings.model.trimmingCharacters(in: .whitespacesAndNewlines)
            if current.isEmpty {
                Button("请先输入模型或刷新列表") {}
                    .disabled(true)
            } else {
                Button(current) {
                    controller.selectModel(current)
                }
            }
        } else {
            ForEach(controller.availableModels, id: \.self) { model in
                Button(model) {
                    controller.selectModel(model)
                }
            }
        }
    }
}

struct ModelEditor: View {
    @ObservedObject var controller: ProxyController
    @State private var preview = ""
    @State private var inspected = ""
    @State private var confirmReload = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text("默认模型（用于 claude-* 自动映射）")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                Button("刷新上游模型") {
                    Task { await controller.fetchModels() }
                }
                .disabled(controller.fetchingModels)
                .buttonStyle(.link)
                .font(.caption)
            }
            HStack(spacing: 8) {
                TextField("输入或选择模型 ID（如 DeepSeek-V4.1-Flash-1214）", text: $controller.settings.model)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.body, design: .monospaced))
                    .onSubmit { controller.selectModel(controller.settings.model) }
                ModelPickerButton(controller: controller)
                Button(action: { controller.copyToClipboard(controller.settings.model, field: "model") }) {
                    Label(
                        controller.copiedField == "model" ? "已复制" : "复制",
                        systemImage: controller.copiedField == "model" ? "checkmark" : "doc.on.doc"
                    )
                    .frame(width: 68)
                }
                .buttonStyle(.bordered)
            }
            HStack {
                Text(controller.modelSyncMessage)
                if let time = controller.modelSyncTime {
                    Text("上次同步 \(time.formatted(date: .abbreviated, time: .standard))")
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)

            DisclosureGroup("模型能力与别名") {
                VStack(alignment: .leading, spacing: 8) {
                    capabilities
                    Divider()
                    HStack {
                        Text("Anthropic 别名").fontWeight(.semibold)
                        Spacer()
                        Button("重新加载") { confirmReload = true }
                            .confirmationDialog("丢弃别名草稿并读取最新配置？", isPresented: $confirmReload) {
                                Button("重新加载", role: .destructive) { controller.reloadAliases() }
                            }
                        Button("新增") { controller.aliasRows.append(AliasRow()) }
                    }
                    ForEach($controller.aliasRows) { $row in
                        HStack {
                            TextField("别名", text: $row.name)
                            Image(systemName: "arrow.right").foregroundStyle(.secondary)
                            TextField("目标模型", text: $row.target)
                            Button("删除", role: .destructive) {
                                let id = row.id
                                controller.aliasRows.removeAll { $0.id == id }
                            }
                        }
                    }
                    TextField("输入请求模型预览，留空使用默认模型", text: $preview)
                    previewResult
                    Text("别名优先于 claude-* 自动映射。保存并重启服务后生效。")
                        .font(.caption).foregroundStyle(.secondary)
                }
                .textFieldStyle(.roundedBorder)
                .padding(.top, 6)
            }
        }
    }

    private var capabilities: some View {
        let id = inspected.isEmpty ? controller.settings.model : inspected
        let info = controller.models.first { $0.id == id }
        let vision = controller.settings.passThroughImages || controller.snapshot?.vision_models.contains(id) == true
        let thinking = controller.snapshot?.thinking_models.contains(id) == true
        return VStack(alignment: .leading, spacing: 4) {
            Picker("查看模型", selection: $inspected) {
                Text("当前默认模型").tag("")
                ForEach(controller.models) { model in Text(model.id).tag(model.id) }
            }
            .onChange(of: controller.availableModels) { ids in
                if !ids.contains(inspected) { inspected = "" }
            }
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 4) {
                capability("上下文", info?.context)
                capability("输出上限", info?.output)
                capability("图片", info?.vision, local: vision ? "允许透传" : nil)
                capability("工具调用", info?.tools)
                capability("思考", info?.thinking, local: thinking ? "解析思考内容" : nil)
            }
            .font(.callout)
        }
    }

    private func capability(_ label: String, _ reported: String?, local: String? = nil) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            Text(reported.map { "\($0)（上游）" } ?? local.map { "\($0)（本地配置）" } ?? "未提供")
                .textSelection(.enabled)
        }
    }

    private var previewResult: some View {
        let requested = preview.trimmingCharacters(in: .whitespacesAndNewlines)
        let useDefault = requested.isEmpty || (controller.settings.autoMapClaude && requested.lowercased().hasPrefix("claude-"))
        do {
            let aliases = try AliasRow.dictionary(controller.aliasRows)
            let result = aliases[requested] ?? (useDefault ? controller.settings.model : requested)
            return Text("最终模型 → \(result)").foregroundColor(.primary)
        } catch {
            return Text(error.localizedDescription).foregroundColor(.red)
        }
    }
}

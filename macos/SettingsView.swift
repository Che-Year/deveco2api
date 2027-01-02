import AppKit
import Foundation
import SwiftUI

// MARK: - Views

struct CopyRow: View {
    let label: String
    let value: String
    let fieldKey: String
    @ObservedObject var controller: ProxyController

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Text(value)
                    .font(.system(.body, design: .monospaced))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(Color(nsColor: .textBackgroundColor))
                    .cornerRadius(6)
                    .overlay(
                        RoundedRectangle(cornerRadius: 6)
                            .stroke(Color.secondary.opacity(0.22), lineWidth: 1)
                    )
                Button(action: { controller.copyToClipboard(value, field: fieldKey) }) {
                    Label(
                        controller.copiedField == fieldKey ? "已复制" : "复制",
                        systemImage: controller.copiedField == fieldKey ? "checkmark" : "doc.on.doc"
                    )
                    .frame(width: 68)
                }
                .buttonStyle(.bordered)
            }
        }
    }
}

/// 按上游口径把 token 数格式化为 m（百万）单位，与客户端一致（ContentView 与状态栏菜单共用）
func appFormatTokens(_ value: Int) -> String {
    let millions = Double(value) / 1_000_000
    if millions >= 1000 {
        return String(format: "%.1fb", millions / 1000)
    }
    return String(format: "%.1fm", millions)
}

struct ContentView: View {
    @ObservedObject var controller: ProxyController
    @State private var showLogs = false
    @State private var showMonitor = false

    private var statusColor: Color {
        if controller.isRunning { return .green }
        if controller.isStarting { return .orange }
        return .secondary
    }

    private var statusLabel: String {
        if controller.isRunning { return "运行中" }
        if controller.isStarting { return "启动中" }
        return "已停止"
    }

    /// 剩余用量不足 10% 显示橙色，不足 3% 显示红色
    private func quotaColor(_ percentLeft: Double) -> Color {
        if percentLeft <= 3 { return .red }
        if percentLeft <= 10 { return .orange }
        return .accentColor
    }

    static func formatTokens(_ value: Int) -> String { appFormatTokens(value) }

    private func formatTokens(_ value: Int) -> String { appFormatTokens(value) }

    /// 状态栏菜单里的用量额度小字：已用 / 总量 + 重置时间
    private func quotaMenuUsageText(_ p: QuotaInfo.Period) -> String { Self.quotaMenuUsageText(p) }

    static func quotaMenuUsageText(_ p: QuotaInfo.Period) -> String {
        var line = "已用 \(appFormatTokens(p.used)) / \(appFormatTokens(p.total))"
        if let reset = p.reset_time {
            line += " · 重置：\(reset)"
        }
        return line
    }

    /// 用量统计卡片里的数值：小数字直接显示精确值，大数字才缩写为 m / b
    private func formatTokenCount(_ value: Int) -> String {
        if value >= 1_000_000 {
            return formatTokens(value)
        }
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.groupingSeparator = ","
        f.usesGroupingSeparator = true
        return f.string(from: NSNumber(value: value)) ?? String(value)
    }

    /// 用量统计卡片：单行「标签 + [说明] + 数值」
    @ViewBuilder
    private func usageBreakdownRow(
        label: String,
        value: Int,
        symbol: String,
        tint: Color,
        note: String? = nil
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol)
                .font(.caption)
                .foregroundStyle(tint)
                .frame(width: 14)
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            if let note {
                Text(note)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(Color.secondary.opacity(0.12), in: Capsule())
            }
            Spacer()
            Text(formatTokenCount(value))
                .font(.system(.callout, design: .monospaced).weight(.medium))
                .monospacedDigit()
                .foregroundStyle(value == 0 ? Color.secondary : Color.primary)
        }
    }

    /// 请求数摘要：「已统计 N 次」；有未上报请求时追加说明
    private func requestSummary(_ u: UsageTotals) -> String {
        if u.unreportedRequestsValue > 0 {
            return "已统计 \(u.requestsValue) 次 · 未上报 \(u.unreportedRequestsValue) 次"
        }
        return "已统计 \(u.requestsValue) 次"
    }

    var body: some View {
        Group {
            if showMonitor {
                MonitorView(endpoint: controller.endpoint) { showMonitor = false }
            } else {
                settingsPage
            }
        }
        .frame(minWidth: 460, idealWidth: 490, minHeight: 540, idealHeight: 600)
    }

    private var settingsPage: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                // Header + Power Toggle
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 8) {
                            Text("DevEco2API")
                                .font(.title2.bold())
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(statusColor)
                                    .frame(width: 8, height: 8)
                                Text(statusLabel)
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(statusColor)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(statusColor.opacity(0.12))
                            .clipShape(Capsule())
                        }
                        Text("Anthropic & OpenAI 本地网关 · 适配 ccswitch / Claude Code")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button { showMonitor = true } label: {
                        Label("监控", systemImage: "chart.bar")
                    }
                    Toggle("", isOn: Binding(
                        get: { controller.isRunning || controller.isStarting },
                        set: { controller.toggleServer($0) }
                    ))
                    .toggleStyle(.switch)
                    .labelsHidden()
                    .controlSize(.large)
                }
                .padding(.bottom, 2)

                if let error = controller.settingsError {
                    HStack {
                        Text(error).foregroundStyle(.red).font(.callout)
                        Spacer()
                        if controller.snapshot == nil {
                            Button("重试") { controller.loadSettingsFromConfig() }
                        }
                    }
                }

                // ccswitch Connection Card
                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("兼容协议")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Spacer()
                            Picker("", selection: Binding(
                                get: { controller.settings.protocolMode },
                                set: { controller.setProtocolMode($0) }
                            )) {
                                ForEach(ApiProtocolMode.allCases) { mode in
                                    Text(mode.title).tag(mode)
                                }
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 240)
                        }

                        CopyRow(
                            label: controller.settings.protocolMode == .openai
                                ? "请求地址 / Base URL（OpenAI 模式已自动补 /v1）"
                                : "请求地址 / Base URL（Anthropic 模式，粘贴到 ccswitch）",
                            value: controller.displayBaseURL,
                            fieldKey: "base_url",
                            controller: controller
                        )

                        VStack(alignment: .leading, spacing: 4) {
                            Text("API Key（x-api-key / Bearer 通用）")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            HStack(spacing: 8) {
                                TextField("sk-deveco2api", text: $controller.settings.apiKey)
                                    .textFieldStyle(.roundedBorder)
                                    .font(.system(.body, design: .monospaced))
                                Button(action: { controller.copyToClipboard(controller.settings.apiKey, field: "api_key") }) {
                                    Label(
                                        controller.copiedField == "api_key" ? "已复制" : "复制",
                                        systemImage: controller.copiedField == "api_key" ? "checkmark" : "doc.on.doc"
                                    )
                                    .frame(width: 68)
                                }
                                .buttonStyle(.bordered)
                                Button("随机") {
                                    controller.regenerateApiKey()
                                }
                                .buttonStyle(.bordered)
                            }
                        }

                        ModelEditor(controller: controller)

                        Text(controller.settings.protocolMode.hint)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    .padding(6)
                } label: {
                    Label("ccswitch 连接信息", systemImage: "link")
                        .font(.subheadline.weight(.semibold))
                }

                // Huawei Account Card
                GroupBox {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            if controller.loggedIn {
                                Label(
                                    controller.userName.isEmpty ? "已登录华为账号" : "已登录：\(controller.userName)",
                                    systemImage: "checkmark.seal.fill"
                                )
                                .foregroundStyle(.green)
                                .font(.subheadline.weight(.medium))
                            } else {
                                Label("未登录华为账号", systemImage: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.orange)
                                    .font(.subheadline.weight(.medium))
                            }
                            if controller.requestCount > 0 {
                                Text("本次运行已转发 \(controller.requestCount) 次请求")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        Spacer()
                        Button(action: { controller.startHuaweiLogin() }) {
                            if controller.isLoggingIn {
                                ProgressView()
                                    .controlSize(.small)
                                    .padding(.horizontal, 12)
                            } else {
                                Text(controller.loggedIn ? "重新登录" : "登录华为账号")
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(controller.isLoggingIn)
                        .alert("华为账号登录失败", isPresented: Binding(
                            get: { controller.loginError != nil },
                            set: { if !$0 { controller.loginError = nil } }
                        )) {
                            Button("查看运行日志") { showLogs = true }
                        } message: {
                            Text(controller.loginError ?? "")
                        }
                    }
                    .padding(6)
                } label: {
                    Label("华为账号", systemImage: "person.badge.key")
                        .font(.subheadline.weight(.semibold))
                }

                // Usage Quota Card
                if let quota = controller.quota, let p = quota.current, controller.loggedIn {
                    GroupBox {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(alignment: .firstTextBaseline) {
                                Text("\(p.percent_left, specifier: "%.1f")% 剩余")
                                    .font(.title3.weight(.semibold))
                                    .foregroundStyle(quotaColor(p.percent_left))
                                Spacer()
                                Text("\(formatTokens(p.used)) / \(formatTokens(p.total))")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .monospacedDigit()
                            }
                            ProgressView(value: max(0, min(1, p.percent_left / 100)))
                                .progressViewStyle(.linear)
                                .tint(quotaColor(p.percent_left))
                            HStack {
                                if quota.stale == true {
                                    Text("上次更新 " + (quota.updated_at ?? ""))
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Text(quota.periodLabel + (p.reset_time.map { " · 重置：\($0)" } ?? ""))
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Button {
                                    Task { await controller.refreshQuota() }
                                } label: {
                                    if controller.isRefreshingQuota {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Image(systemName: "arrow.clockwise")
                                    }
                                }
                                .buttonStyle(.borderless)
                                .help("刷新用量")
                                .disabled(controller.isRefreshingQuota)
                            }
                        }
                        .padding(6)
                    } label: {
                        Label("用量额度", systemImage: "chart.bar.fill")
                            .font(.subheadline.weight(.semibold))
                    }
                }

                // Usage Statistics Card（本次运行累计，来自后端 /api/status 的 usage）
                if let u = controller.usage {
                    GroupBox {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(alignment: .firstTextBaseline) {
                                Text("总用量")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Text(formatTokenCount(u.totalValue))
                                    .font(.system(.title3, design: .rounded).weight(.semibold))
                                    .monospacedDigit()
                            }
                            Divider()
                            usageBreakdownRow(label: "输入", value: u.inputValue, symbol: "arrow.down.left.circle", tint: .blue)
                            usageBreakdownRow(label: "输出", value: u.outputValue, symbol: "arrow.up.right.circle", tint: .green)
                            usageBreakdownRow(
                                label: "缓存命中",
                                value: u.cacheReadValue,
                                symbol: "bolt.circle",
                                tint: .orange,
                                note: u.cacheReadValue > 0 ? nil : "上游未提供"
                            )
                            usageBreakdownRow(
                                label: "缓存写入",
                                value: u.cacheCreationValue,
                                symbol: "square.and.arrow.down",
                                tint: .purple,
                                note: u.cacheCreationValue > 0 ? nil : "上游未提供"
                            )
                            if let percent = controller.estimatedHitPercent {
                                HStack {
                                    Text("最近请求前缀复用（估算）")
                                    Spacer()
                                    Text("~\(percent, specifier: "%.1f")%").monospacedDigit()
                                }
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            }
                            HStack {
                                Text("请求")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Text(requestSummary(u))
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .monospacedDigit()
                            }
                        }
                        .padding(6)
                    } label: {
                        Label("用量统计", systemImage: "chart.line.uptrend.xyaxis")
                            .font(.subheadline.weight(.semibold))
                    }
                }

                // Settings Card
                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("监听端口")
                            Spacer()
                            TextField("10102", text: $controller.settings.port)
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 90)
                                .multilineTextAlignment(.trailing)
                                .font(.system(.body, design: .monospaced))
                        }
                        Toggle("会话复用（防 5 次/分限流，推荐开启）", isOn: $controller.settings.sessionReuse)
                        Toggle("自动映射 claude-* 模型名到默认模型", isOn: $controller.settings.autoMapClaude)
                        Toggle("图片模态透传（绕过白名单，直接发图给上游）", isOn: $controller.settings.passThroughImages)
                        Toggle("打开软件时自动启动服务", isOn: $controller.settings.autoStart)
                        Toggle("开机自动启动", isOn: Binding(
                            get: { controller.settings.launchAtLogin },
                            set: { controller.setLaunchAtLogin($0) }
                        ))

                        HStack {
                            if !controller.lastError.isEmpty {
                                Text(controller.lastError)
                                    .font(.caption2)
                                    .foregroundStyle(.red)
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                            }
                            Spacer()
                            Button("保存并重启服务") {
                                if controller.saveSettingsToConfig() { controller.restartServer() }
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(6)
                } label: {
                    Label("代理设置", systemImage: "slider.horizontal.3")
                        .font(.subheadline.weight(.semibold))
                }

                // Logs
                DisclosureGroup(isExpanded: $showLogs) {
                    VStack(alignment: .trailing, spacing: 6) {
                        ScrollView {
                            Text(controller.logText.isEmpty ? "暂无日志" : controller.logText)
                                .font(.system(size: 11, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                                .padding(8)
                        }
                        .frame(height: 140)
                        .background(Color(nsColor: .textBackgroundColor))
                        .cornerRadius(6)
                        .overlay(
                            RoundedRectangle(cornerRadius: 6)
                                .stroke(Color.secondary.opacity(0.2), lineWidth: 1)
                        )
                        Button("清空日志") {
                            controller.clearLog()
                        }
                        .font(.caption)
                        .buttonStyle(.borderless)
                    }
                    .padding(.top, 6)
                } label: {
                    Label("运行日志", systemImage: "terminal")
                        .font(.subheadline.weight(.semibold))
                }
            }
            .padding(18)
        }
    }
}

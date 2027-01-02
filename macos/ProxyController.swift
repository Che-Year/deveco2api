import AppKit
import Foundation
import SwiftUI

// MARK: - Controller

@MainActor
final class ProxyController: ObservableObject {
    @Published var settings = AppSettings()
    @Published var isRunning = false
    @Published var isStarting = false
    @Published var isLoggingIn = false
    @Published var loginError: String?
    @Published var loggedIn = false
    @Published var userName = ""
    @Published var requestCount = 0
    @Published var quota: QuotaInfo?
    @Published var usage: UsageTotals?
    @Published var estimatedHitPercent: Double?
    @Published var isRefreshingQuota = false
    @Published var lastError = ""
    @Published var models: [ModelsResponse.ModelItem] = []
    @Published var modelSyncTime: Date?
    @Published var modelSyncMessage = ""
    @Published var fetchingModels = false
    @Published var aliasRows: [AliasRow] = []
    @Published var settingsError: String?
    @Published private(set) var snapshot: SettingsSnapshot?
    private var originalAliases: [String: String] = [:]
    private var serverGeneration = UUID()
    var availableModels: [String] { models.map(\.id) }
    var endpoint: GatewayEndpoint? { isRunning ? snapshot?.endpoint : nil }
    private var bridge: SettingsBridge { SettingsBridge(python: pythonURL, backend: backendDir, config: configURL) }
    @Published var logText = ""
    @Published var copiedField: String?

    private var serverProcess: Process?
    private var loginProcess: Process?
    private var stdoutPipe: Pipe?
    private var statusTimer: Timer?

    private let appSupportDir: URL
    private let configURL: URL
    private let backendDir: URL
    private let pythonURL: URL
    private let launchAgentLabel = "com.local.deveco2api.login"
    private var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents", isDirectory: true)
            .appendingPathComponent("\(launchAgentLabel).plist")
    }

    init() {
        let fm = FileManager.default
        let support = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("DevEco2API", isDirectory: true)
        try? fm.createDirectory(at: support, withIntermediateDirectories: true)
        self.appSupportDir = support
        self.configURL = support.appendingPathComponent("config.toml")

        // 优先使用 .app Bundle 内置 backend，其次回退到当前工程目录
        let resources = Bundle.main.resourceURL
        let bundledBackend = resources?.appendingPathComponent("backend", isDirectory: true)
        if let bb = bundledBackend, fm.fileExists(atPath: bb.appendingPathComponent("main.py").path) {
            self.backendDir = bb
        } else {
            self.backendDir = URL(fileURLWithPath: fm.currentDirectoryPath, isDirectory: true)
        }

        // 发行包使用本机架构的内置环境，开发模式使用项目虚拟环境。
        #if arch(arm64)
        let runtime = "python-arm64"
        #else
        let runtime = "python-x86_64"
        #endif
        if let resources, backendDir == bundledBackend {
            self.pythonURL = resources.appendingPathComponent("\(runtime)/bin/python3.13")
        } else {
            self.pythonURL = backendDir.appendingPathComponent(".venv/bin/python")
        }

        loadSettingsFromConfig()

        let autoStartDefault = UserDefaults.standard.object(forKey: "autoStart") as? Bool ?? true
        settings.autoStart = autoStartDefault
        if let savedMode = UserDefaults.standard.string(forKey: "protocolMode"),
           let parsed = ApiProtocolMode(rawValue: savedMode) {
            settings.protocolMode = parsed
        }
        settings.launchAtLogin = FileManager.default.fileExists(atPath: launchAgentURL.path)

        appendLog("工作配置: \(configURL.path)")
        appendLog("后端目录: \(backendDir.path)")
        appendLog("Python: \(pythonURL.path)")

        if settings.autoStart {
            startServer()
        }
        startStatusPolling()
    }

    var baseURL: String {
        let portStr = settings.port.trimmingCharacters(in: .whitespacesAndNewlines)
        let hostStr = settings.host.trimmingCharacters(in: .whitespacesAndNewlines)
        return "http://\(hostStr.isEmpty ? "127.0.0.1" : hostStr):\(portStr.isEmpty ? "10102" : portStr)"
    }

    var displayBaseURL: String {
        switch settings.protocolMode {
        case .anthropic:
            return baseURL
        case .openai:
            return "\(baseURL)/v1"
        }
    }

    func setProtocolMode(_ mode: ApiProtocolMode) {
        settings.protocolMode = mode
        UserDefaults.standard.set(mode.rawValue, forKey: "protocolMode")
    }

    var anthropicMessagesURL: String {
        "\(baseURL)/v1/messages"
    }

    // MARK: - Config Sync (via Python TOML helper)

    private func setAliases(_ aliases: [String: String]) {
        originalAliases = aliases
        aliasRows = aliases.sorted { $0.key < $1.key }.map { AliasRow(name: $0.key, target: $0.value) }
    }

    private func applySettings(_ value: SettingsSnapshot) {
        snapshot = value
        settings.host = value.host
        settings.port = String(value.port)
        settings.apiKey = value.api_key
        settings.model = value.model
        settings.sessionReuse = value.session_reuse
        settings.autoMapClaude = value.auto_map_claude_models
        settings.passThroughImages = value.pass_through_images
        setAliases(value.aliases)
        loggedIn = value.logged_in
        userName = value.user_name
        settingsError = nil
    }

    func loadSettingsFromConfig() {
        do { applySettings(try bridge.sync()) }
        catch { settingsError = error.localizedDescription }
    }

    func reloadAliases() {
        do {
            let latest = try bridge.sync()
            if snapshot == nil { applySettings(latest) }
            else { setAliases(latest.aliases) }
            settingsError = nil
        } catch { settingsError = error.localizedDescription }
    }

    @discardableResult
    func saveSettingsToConfig() -> Bool {
        guard let snapshot else {
            settingsError = "配置尚未成功加载，请重新读取配置。"
            return false
        }
        do {
            let fields = try snapshot.changes(settings)
            let aliases = try AliasRow.dictionary(aliasRows)
            let payload: [String: Any] = ["fields": fields, "aliases": aliases, "original": originalAliases]
            if !fields.isEmpty || aliases != originalAliases {
                applySettings(try bridge.sync(payload))
            }
            UserDefaults.standard.set(settings.autoStart, forKey: "autoStart")
            settingsError = nil
            return true
        } catch {
            settingsError = error.localizedDescription
            return false
        }
    }

    // MARK: - Server Lifecycle

    func toggleServer(_ shouldRun: Bool) {
        if shouldRun {
            startServer()
        } else {
            stopServer()
        }
    }

    func startServer() {
        if isRunning || isStarting { return }
        guard saveSettingsToConfig() else { return }
        serverGeneration = UUID()
        isStarting = true
        lastError = ""

        let proc = Process()
        proc.executableURL = pythonURL
        proc.currentDirectoryURL = backendDir
        proc.arguments = [
            "-B", "-s", "-u",
            backendDir.appendingPathComponent("main.py").path,
            "--config", configURL.path,
            "--lazy-auth",
        ]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        self.stdoutPipe = pipe

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let line = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor [weak self] in
                self?.appendLog(line, newline: false)
            }
        }

        proc.terminationHandler = { [weak self] p in
            Task { @MainActor [weak self] in
                guard let self, self.serverProcess === p else { return }
                self.stdoutPipe?.fileHandleForReading.readabilityHandler = nil
                self.serverProcess = nil
                self.isRunning = false
                self.isStarting = false
                self.appendLog("服务已退出 (code=\(p.terminationStatus))")
            }
        }

        do {
            try proc.run()
            self.serverProcess = proc
            appendLog("正在启动 DevEco2API (\(baseURL)) ...")
            Task { await waitUntilHealthy(proc) }
        } catch {
            isStarting = false
            isRunning = false
            lastError = error.localizedDescription
            appendLog("启动失败: \(error.localizedDescription)")
        }
    }

    func stopServer() {
        serverGeneration = UUID()
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        if let proc = serverProcess, proc.isRunning {
            appendLog("正在停止服务...")
            proc.terminate()
        }
        serverProcess = nil
        isRunning = false
        isStarting = false
    }

    func restartServer() {
        stopServer()
        let generation = serverGeneration
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 500_000_000)
            if generation == serverGeneration { startServer() }
        }
    }

    /// 从下拉菜单选定模型后立即持久化到 config.toml 并让服务用新模型。
    /// 以前选中只改内存里的 settings.model 不保存，重启 App / 重新加载配置后就会变回旧模型；
    /// 同时运行中的后端仍持有旧 config 快照，token 刷新写回配置时会用旧 model 覆盖磁盘。
    func selectModel(_ model: String) {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        settings.model = trimmed
        guard saveSettingsToConfig() else { return }
        appendLog("已选择模型：\(trimmed)（已保存到配置）")
        restartServerIfActive()
    }

    /// 选模型/随机 Key 之后让运行中的服务用新配置生效；服务原本没在跑就保持停止。
    /// 重启中（isStarting）也算在跑，否则「启动后立刻选模型」会丢掉这次重启。
    func restartServerIfActive() {
        if isRunning || isStarting || serverProcess != nil {
            restartServer()
        }
    }

    func shutdownForQuit() {
        statusTimer?.invalidate()
        loginProcess?.terminate()
        if let proc = serverProcess, proc.isRunning {
            proc.terminate()
            proc.waitUntilExit()
        }
    }

    private func waitUntilHealthy(_ process: Process) async {
        for _ in 0..<25 {
            guard serverProcess === process else { return }
            if await fetchStatus(), serverProcess === process {
                isStarting = false
                isRunning = true
                appendLog("服务已就绪: \(baseURL)")
                return
            }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        if serverProcess === process, process.isRunning {
            isStarting = false
            isRunning = true
        }
    }

    // MARK: - Login Flow

    func startHuaweiLogin() {
        if isLoggingIn { return }
        guard saveSettingsToConfig() else { return }
        loginError = nil
        isLoggingIn = true
        appendLog("正在启动华为账号 OAuth 登录，请在弹出的浏览器中完成授权...")

        let proc = Process()
        proc.executableURL = pythonURL
        proc.currentDirectoryURL = backendDir
        proc.arguments = [
            "-B", "-s", "-u",
            backendDir.appendingPathComponent("main.py").path,
            "--config", configURL.path,
            "--force-login",
        ]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let line = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor [weak self] in
                self?.appendLog(line, newline: false)
            }
        }
        proc.terminationHandler = { [weak self] p in
            Task { @MainActor [weak self] in
                guard let self else { return }
                pipe.fileHandleForReading.readabilityHandler = nil
                self.loginProcess = nil
                self.isLoggingIn = false
                if p.terminationStatus == 0 {
                    self.appendLog("华为账号登录成功！正在重新加载服务...")
                    self.loadSettingsFromConfig()
                    if self.isRunning {
                        self.restartServer()
                    }
                } else {
                    self.loginError = "登录未完成，请查看运行日志。"
                    self.appendLog("华为账号登录未完成 (code=\(p.terminationStatus))")
                }
            }
        }

        do {
            try proc.run()
            self.loginProcess = proc
        } catch {
            isLoggingIn = false
            loginError = error.localizedDescription
            appendLog("启动登录流程失败: \(error.localizedDescription)")
        }
    }

    // MARK: - Status & Models

    private func startStatusPolling() {
        statusTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isRunning, !NSApp.isHidden,
                      NSApp.windows.contains(where: { $0.isVisible && !$0.isMiniaturized && $0.occlusionState.contains(.visible) })
                else { return }
                _ = await self.fetchStatus()
            }
        }
    }

    @discardableResult
    func fetchStatus() async -> Bool {
        guard let saved = snapshot, let url = URL(string: "\(saved.endpoint.baseURL)/api/status") else { return false }
        let generation = serverGeneration
        var req = URLRequest(url: url)
        req.timeoutInterval = 2.0
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard generation == serverGeneration, let http = resp as? HTTPURLResponse, http.statusCode == 200 else { return false }
            let st = try JSONDecoder().decode(BackendStatus.self, from: data)
            loggedIn = st.logged_in
            userName = st.user_name ?? ""
            requestCount = st.request_count ?? 0
            lastError = st.last_error ?? ""
            quota = st.quota
            usage = st.usage
            estimatedHitPercent = st.estimated_hit_percent
            return true
        } catch {
            return false
        }
    }

    /// 强制刷新用量配额（绕过后端 30 秒缓存）。
    func refreshQuota() async {
        guard let endpoint, let url = URL(string: "\(endpoint.baseURL)/api/status?refresh_quota=true") else { return }
        isRefreshingQuota = true
        defer { Task { @MainActor in self.isRefreshingQuota = false } }
        var req = URLRequest(url: url)
        req.timeoutInterval = 15.0
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else { return }
            let st = try JSONDecoder().decode(BackendStatus.self, from: data)
            quota = st.quota
            usage = st.usage
            estimatedHitPercent = st.estimated_hit_percent
        } catch {
            appendLog("刷新用量失败: \(error.localizedDescription)")
        }
    }

    func fetchModels() async {
        guard !fetchingModels else { return }
        guard let endpoint else {
            modelSyncMessage = "请先开启服务"
            return
        }
        let generation = serverGeneration
        fetchingModels = true
        modelSyncMessage = "正在同步…"
        defer { fetchingModels = false }
        do {
            let response: ModelsResponse = try await endpoint.request("/v1/models")
            guard generation == serverGeneration, isRunning else {
                modelSyncMessage = "服务已变更，请重新同步"
                return
            }
            var ids = Set<String>()
            let items = response.data.filter { !$0.id.isEmpty && ids.insert($0.id).inserted }
            guard !items.isEmpty else {
                modelSyncMessage = "上游未返回可用模型"
                return
            }
            models = items
            modelSyncTime = Date()
            modelSyncMessage = "已获取 \(items.count) 个模型"
        } catch {
            modelSyncMessage = "刷新失败，请重试"
        }
    }

    // MARK: - Helpers

    func setLaunchAtLogin(_ enabled: Bool) {
        let fm = FileManager.default
        let dir = launchAgentURL.deletingLastPathComponent()
        if enabled {
            let appPath = Bundle.main.bundlePath
            let plist: [String: Any] = [
                "Label": launchAgentLabel,
                "ProgramArguments": ["/usr/bin/open", "-a", appPath],
                "RunAtLoad": true,
            ]
            do {
                try fm.createDirectory(at: dir, withIntermediateDirectories: true)
                let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
                try data.write(to: launchAgentURL, options: .atomic)
                settings.launchAtLogin = true
                appendLog("已开启开机自启: \(launchAgentURL.path)")
            } catch {
                settings.launchAtLogin = false
                appendLog("开启开机自启失败: \(error.localizedDescription)")
            }
        } else {
            do {
                if fm.fileExists(atPath: launchAgentURL.path) {
                    try fm.removeItem(at: launchAgentURL)
                }
                settings.launchAtLogin = false
                appendLog("已关闭开机自启")
            } catch {
                appendLog("关闭开机自启失败: \(error.localizedDescription)")
            }
        }
    }

    func copyToClipboard(_ value: String, field: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(value, forType: .string)
        copiedField = field
        Task {
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            if copiedField == field {
                copiedField = nil
            }
        }
    }

    func regenerateApiKey() {
        let chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        let rand = (0..<24).compactMap { _ in chars.randomElement() }
        settings.apiKey = "sk-deveco-\(String(rand))"
        guard saveSettingsToConfig() else { return }
        restartServerIfActive()
    }

    func appendLog(_ text: String, newline: Bool = true) {
        let entry = newline ? "\(text)\n" : text
        logText += entry
        if logText.count > 16000 {
            logText = String(logText.suffix(12000))
        }
    }

    func clearLog() {
        logText = ""
    }
}

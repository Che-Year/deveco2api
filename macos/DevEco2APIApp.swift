import AppKit
import Foundation
import SwiftUI

// MARK: - Models

enum ApiProtocolMode: String, CaseIterable, Identifiable {
    case anthropic = "anthropic"
    case openai = "openai"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .anthropic: return "Anthropic 兼容"
        case .openai: return "OpenAI 兼容"
        }
    }

    var hint: String {
        switch self {
        case .anthropic:
            return "提示：Anthropic 模式不带 /v1，Claude Code / ccswitch 会自动请求 /v1/messages。"
        case .openai:
            return "提示：OpenAI 模式已自动补上 /v1，客户端会请求 /v1/chat/completions。"
        }
    }
}

struct AppSettings: Equatable {
    var host: String = "127.0.0.1"
    var port: String = "10102"
    var apiKey: String = "sk-deveco2api"
    var model: String = "DeepSeek-V4.1-Flash-1214"
    var sessionReuse: Bool = true
    var autoMapClaude: Bool = true
    var passThroughImages: Bool = false
    var autoStart: Bool = true
    var launchAtLogin: Bool = false
    var protocolMode: ApiProtocolMode = .anthropic
}

struct BackendStatus: Decodable {
    let status: String
    let logged_in: Bool
    let user_name: String?
    let user_id: String?
    let model: String?
    let host: String?
    let port: Int?
    let session_reuse: Bool?
    let auto_map_claude_models: Bool?
    let pass_through_images: Bool?
    let request_count: Int?
    let last_model: String?
    let last_error: String?
    let quota: QuotaInfo?
    let usage: UsageTotals?
    let estimated_hit_percent: Double?
}

/// 本次运行内的 token 用量累计（后端从上游 usage 累加，不是估算）。
/// requests / unreported_requests 统计口径：
/// - requests：成功从上游拿到 usage 并已累计 token 的请求数；
/// - unreported_requests：上游没给 usage 的请求（流中断、报错、上游不再附带 usage 帧），
///   这部分 token 没计入，不能当成 0。
struct UsageTotals: Decodable {
    let requests: Int?
    let unreported_requests: Int?
    let input_tokens: Int?
    let output_tokens: Int?
    let cache_read_input_tokens: Int?
    let cache_creation_input_tokens: Int?
    let total_tokens: Int?

    var requestsValue: Int { requests ?? 0 }
    var unreportedRequestsValue: Int { unreported_requests ?? 0 }
    var inputValue: Int { input_tokens ?? 0 }
    var outputValue: Int { output_tokens ?? 0 }
    // 缓存命中恒为 0 是上游不提供可信缓存数据，不是真的「没有命中」；
    // UI 上单独标注「上游未提供」，不参与总用量。
    var cacheReadValue: Int { cache_read_input_tokens ?? 0 }
    var cacheCreationValue: Int { cache_creation_input_tokens ?? 0 }
    /// 总用量 = 输入 + 输出（= 上游 prompt_tokens + completion_tokens）
    var totalValue: Int { total_tokens ?? (inputValue + outputValue) }
}

struct QuotaInfo: Decodable {
    struct Period: Decodable {
        let period_hours: Int?
        let reset_time: String?
        let total: Int
        let used: Int
        let remaining: Int
        let percent_left: Double
    }
    let primary: String
    let periods: [String: Period]
    let stale: Bool?
    let updated_at: String?

    var current: Period? { periods[primary] ?? periods.values.first }

    var periodLabel: String {
        switch primary {
        case "hourly": return "每日额度"
        case "weekly": return "每周额度"
        case "monthly": return "每月额度"
        default: return "额度"
        }
    }
}

struct ModelsResponse: Decodable {
    struct ModelItem: Decodable {
        let id: String
    }
    let data: [ModelItem]
}

// MARK: - Controller

@MainActor
final class ProxyController: ObservableObject {
    @Published var settings = AppSettings()
    @Published var isRunning = false
    @Published var isStarting = false
    @Published var isLoggingIn = false
    @Published var loggedIn = false
    @Published var userName = ""
    @Published var requestCount = 0
    @Published var quota: QuotaInfo?
    @Published var usage: UsageTotals?
    @Published var estimatedHitPercent: Double?
    @Published var isRefreshingQuota = false
    @Published var lastError = ""
    @Published var availableModels: [String] = []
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

        // 解析 Python 解释器路径：打包的 universal2 App 自带 arm64 运行时
        // （Contents/Resources/python-arm64/bin/python3.13），在 Apple Silicon 上优先用它；
        // x86_64 仍沿用原来的顺序：记录的 repo venv → bundle 内 venv → 系统 python3。
        let bundledArm64Python = resources?.appendingPathComponent("python-arm64/bin/python3.13")
        let bundledArm64Available: Bool = {
            guard let bundledArm64Python else { return false }
            return fm.isExecutableFile(atPath: bundledArm64Python.path)
        }()
        var chosenPython = URL(fileURLWithPath: "/usr/bin/python3")
        let recordedPythonURL: URL? = {
            guard let pathURL = resources?.appendingPathComponent("python_path.txt"),
                  let content = try? String(contentsOf: pathURL, encoding: .utf8) else {
                return nil
            }
            let trimmed = content.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : URL(fileURLWithPath: trimmed)
        }()
        #if arch(arm64)
        // Apple Silicon 原生切片：x86_64 的 .venv / python_path.txt（在 Intel 上构建时写入）
        // 在无 Rosetta 的 arm64 机器上无法运行，且依赖可能缺 arm64 版本，故 bundle 内运行时最优先。
        let prefersBundledArm64 = true
        #else
        let prefersBundledArm64 = false
        #endif
        var candidates: [URL?] = []
        if prefersBundledArm64 && bundledArm64Available {
            candidates.append(bundledArm64Python)
        }
        candidates.append(contentsOf: [
            recordedPythonURL,
            backendDir.appendingPathComponent(".venv/bin/python"),
            URL(fileURLWithPath: "/opt/anaconda3/bin/python3"),
            URL(fileURLWithPath: "/usr/local/bin/python3"),
        ])
        for case let candidate? in candidates {
            if fm.isExecutableFile(atPath: candidate.path) {
                chosenPython = candidate
                break
            }
        }
        self.pythonURL = chosenPython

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
        if let arm64P = bundledArm64Python, bundledArm64Available {
            appendLog("内置 arm64 Python: \(arm64P.path)")
        }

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

    func loadSettingsFromConfig() {
        let script = """
        import json, sys, pathlib
        sys.path.insert(0, sys.argv[1])
        from deveco2api.config import Config, load_config, save_config
        p = pathlib.Path(sys.argv[2])
        if not p.exists():
            cfg = Config()
            save_config(cfg, p)
        else:
            cfg = load_config(p)
        print(json.dumps({
            "host": cfg.server.host,
            "port": str(cfg.server.port),
            "api_key": cfg.server.api_key,
            "model": cfg.deveco.model,
            "session_reuse": bool(cfg.deveco.session_reuse),
            "auto_map_claude_models": bool(cfg.deveco.auto_map_claude_models),
            "pass_through_images": bool(cfg.deveco.pass_through_images),
            "logged_in": bool(cfg.deveco.auth.access_token),
            "user_name": cfg.deveco.auth.user_name or "",
        }, ensure_ascii=False))
        """
        guard let output = runPythonHelper(script: script, args: [backendDir.path, configURL.path]),
              let data = output.data(using: .utf8),
              let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return
        }
        settings.host = (dict["host"] as? String) ?? settings.host
        settings.port = (dict["port"] as? String) ?? settings.port
        settings.apiKey = (dict["api_key"] as? String) ?? settings.apiKey
        settings.model = (dict["model"] as? String) ?? settings.model
        settings.sessionReuse = (dict["session_reuse"] as? Bool) ?? settings.sessionReuse
        settings.autoMapClaude = (dict["auto_map_claude_models"] as? Bool) ?? settings.autoMapClaude
        settings.passThroughImages = (dict["pass_through_images"] as? Bool) ?? settings.passThroughImages
        loggedIn = (dict["logged_in"] as? Bool) ?? false
        userName = (dict["user_name"] as? String) ?? ""
    }

    func saveSettingsToConfig() {
        UserDefaults.standard.set(settings.autoStart, forKey: "autoStart")
        let portInt = Int(settings.port.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 10102
        let payload: [String: Any] = [
            "host": settings.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "127.0.0.1" : settings.host.trimmingCharacters(in: .whitespacesAndNewlines),
            "port": portInt,
            "api_key": settings.apiKey.trimmingCharacters(in: .whitespacesAndNewlines),
            "model": settings.model.trimmingCharacters(in: .whitespacesAndNewlines),
            "session_reuse": settings.sessionReuse,
            "auto_map_claude_models": settings.autoMapClaude,
            "pass_through_images": settings.passThroughImages,
        ]
        guard let jsonData = try? JSONSerialization.data(withJSONObject: payload),
              let jsonStr = String(data: jsonData, encoding: .utf8)
        else { return }

        let script = """
        import json, sys, pathlib
        sys.path.insert(0, sys.argv[1])
        from deveco2api.config import edit_config
        upd = json.loads(sys.argv[3])
        with edit_config(sys.argv[2]) as cfg:
            cfg.server.host = upd["host"]
            cfg.server.port = int(upd["port"])
            cfg.server.api_key = upd["api_key"]
            cfg.deveco.model = upd["model"]
            cfg.deveco.session_reuse = bool(upd["session_reuse"])
            cfg.deveco.auto_map_claude_models = bool(upd["auto_map_claude_models"])
            cfg.deveco.pass_through_images = bool(upd["pass_through_images"])
        print("OK")
        """
        guard runPythonHelper(script: script, args: [backendDir.path, configURL.path, jsonStr])?
            .trimmingCharacters(in: .whitespacesAndNewlines) == "OK" else {
            appendLog("配置保存失败，请检查配置文件")
            return
        }
        appendLog("配置已保存 (model=\(settings.model), port=\(portInt), session_reuse=\(settings.sessionReuse))")
    }

    private func runPythonHelper(script: String, args: [String]) -> String? {
        let proc = Process()
        proc.executableURL = pythonURL
        proc.arguments = ["-c", script] + args
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        do {
            try proc.run()
            proc.waitUntilExit()
            let data = outPipe.fileHandleForReading.readDataToEndOfFile()
            if proc.terminationStatus != 0 {
                let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
                if let errStr = String(data: errData, encoding: .utf8), !errStr.isEmpty {
                    appendLog("配置脚本错误: \(errStr.trimmingCharacters(in: .whitespacesAndNewlines))")
                }
                return nil
            }
            return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            appendLog("无法调用 Python: \(error.localizedDescription)")
            return nil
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
        saveSettingsToConfig()
        isStarting = true
        lastError = ""

        let proc = Process()
        proc.executableURL = pythonURL
        proc.currentDirectoryURL = backendDir
        proc.arguments = [
            "-u",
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
                guard let self else { return }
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
            Task {
                await waitUntilHealthy()
            }
        } catch {
            isStarting = false
            isRunning = false
            lastError = error.localizedDescription
            appendLog("启动失败: \(error.localizedDescription)")
        }
    }

    func stopServer() {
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
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 500_000_000)
            startServer()
        }
    }

    /// 从下拉菜单选定模型后立即持久化到 config.toml 并让服务用新模型。
    /// 以前选中只改内存里的 settings.model 不保存，重启 App / 重新加载配置后就会变回旧模型；
    /// 同时运行中的后端仍持有旧 config 快照，token 刷新写回配置时会用旧 model 覆盖磁盘。
    func selectModel(_ model: String) {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        settings.model = trimmed
        saveSettingsToConfig()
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

    private func waitUntilHealthy() async {
        for _ in 0..<25 {
            if serverProcess == nil { break }
            if await fetchStatus() {
                isStarting = false
                isRunning = true
                appendLog("服务已就绪: \(baseURL)")
                return
            }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        if serverProcess?.isRunning == true {
            isStarting = false
            isRunning = true
        }
    }

    // MARK: - Login Flow

    func startHuaweiLogin() {
        if isLoggingIn { return }
        saveSettingsToConfig()
        isLoggingIn = true
        appendLog("正在启动华为账号 OAuth 登录，请在弹出的浏览器中完成授权...")

        let proc = Process()
        proc.executableURL = pythonURL
        proc.currentDirectoryURL = backendDir
        proc.arguments = [
            "-u",
            backendDir.appendingPathComponent("main.py").path,
            "--config", configURL.path,
            "--login",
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
                    self.appendLog("华为账号登录未完成 (code=\(p.terminationStatus))")
                }
            }
        }

        do {
            try proc.run()
            self.loginProcess = proc
        } catch {
            isLoggingIn = false
            appendLog("启动登录流程失败: \(error.localizedDescription)")
        }
    }

    // MARK: - Status & Models

    private func startStatusPolling() {
        statusTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isRunning else { return }
                _ = await self.fetchStatus()
            }
        }
    }

    @discardableResult
    func fetchStatus() async -> Bool {
        guard let url = URL(string: "\(baseURL)/api/status") else { return false }
        var req = URLRequest(url: url)
        req.timeoutInterval = 2.0
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else { return false }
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
        guard isRunning, let url = URL(string: "\(baseURL)/api/status?refresh_quota=true") else { return }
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
        guard isRunning else {
            appendLog("请先开启服务后再拉取模型列表")
            return
        }
        guard let url = URL(string: "\(baseURL)/v1/models") else { return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 10.0
        req.setValue("Bearer \(settings.apiKey)", forHTTPHeaderField: "Authorization")
        req.setValue(settings.apiKey, forHTTPHeaderField: "x-api-key")
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
                appendLog("拉取模型列表失败: HTTP \((resp as? HTTPURLResponse)?.statusCode ?? 0)")
                return
            }
            let decoded = try JSONDecoder().decode(ModelsResponse.self, from: data)
            let ids = decoded.data.map(\.id)
            availableModels = ids
            appendLog("已获取 \(ids.count) 个可用模型: \(ids.joined(separator: ", "))")
        } catch {
            appendLog("拉取模型列表异常: \(error.localizedDescription)")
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
        saveSettingsToConfig()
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

// MARK: - Views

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
                    Toggle("", isOn: Binding(
                        get: { controller.isRunning || controller.isStarting },
                        set: { controller.toggleServer($0) }
                    ))
                    .toggleStyle(.switch)
                    .labelsHidden()
                    .controlSize(.large)
                }
                .padding(.bottom, 2)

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

                        VStack(alignment: .leading, spacing: 4) {
                            HStack {
                                Text("默认模型（用于 claude-* 自动映射）")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Button("刷新上游模型") {
                                    Task { await controller.fetchModels() }
                                }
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
                        }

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
                                controller.saveSettingsToConfig()
                                controller.restartServer()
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
        .frame(minWidth: 460, idealWidth: 490, minHeight: 540, idealHeight: 600)
    }
}

// MARK: - App Delegate & Entry

final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var controller: ProxyController?

    func applicationWillTerminate(_ notification: Notification) {
        controller?.shutdownForQuit()
    }
}

@main
struct DevEco2APIApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var controller = ProxyController()

    var body: some Scene {
        WindowGroup("DevEco2API") {
            ContentView(controller: controller)
                .onAppear {
                    appDelegate.controller = controller
                }
        }
        .windowResizability(.contentSize)

        MenuBarExtra {
            Text(controller.isRunning ? "运行中 · \(controller.displayBaseURL)" : "已停止")
            if let quota = controller.quota, let p = quota.current {
                Divider()
                Text("\(quota.periodLabel)：剩余 \(ContentView.formatTokens(p.remaining))（\(String(format: "%.1f", p.percent_left))%）")
                Text(ContentView.quotaMenuUsageText(p))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if controller.loggedIn {
                Divider()
                Text("用量额度：暂无数据")
                    .foregroundStyle(.secondary)
            }
            Divider()
            Button(controller.isRunning ? "停止服务" : "启动服务") {
                controller.toggleServer(!controller.isRunning)
            }
            Divider()
            Button("复制 Base URL (\(controller.settings.protocolMode == .openai ? "OpenAI /v1" : "Anthropic"))") {
                controller.copyToClipboard(controller.displayBaseURL, field: "base_url")
            }
            Button("复制 API Key") {
                controller.copyToClipboard(controller.settings.apiKey, field: "api_key")
            }
            Divider()
            Button("打开主界面") {
                NSApp.activate(ignoringOtherApps: true)
                for window in NSApp.windows {
                    window.makeKeyAndOrderFront(nil)
                }
            }
            Button("退出") {
                controller.shutdownForQuit()
                NSApp.terminate(nil)
            }
        } label: {
            Image(systemName: controller.isRunning ? "bolt.horizontal.circle.fill" : "bolt.horizontal.circle")
        }
    }
}

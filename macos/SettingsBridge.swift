import Foundation

struct AliasRow: Identifiable, Equatable {
    let id = UUID()
    var name: String = ""
    var target: String = ""

    static func dictionary(_ rows: [AliasRow]) throws -> [String: String] {
        var aliases: [String: String] = [:]
        for row in rows {
            let name = row.name.trimmingCharacters(in: .whitespacesAndNewlines)
            let target = row.target.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty, !target.isEmpty else { throw SettingsError("请填写别名及目标模型，或删除空行。") }
            guard aliases[name] == nil else { throw SettingsError("别名 \(name) 重复。") }
            aliases[name] = target
        }
        for key in aliases.keys {
            var current = key
            var visited = Set<String>()
            while let next = aliases[current] {
                guard visited.insert(current).inserted else { throw SettingsError("别名 \(current) 存在循环引用。") }
                current = next
            }
        }
        return aliases
    }
}

struct SettingsError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct SettingsSnapshot: Decodable {
    let host: String
    let port: Int
    let api_key: String
    let model: String
    let session_reuse: Bool
    let auto_map_claude_models: Bool
    let pass_through_images: Bool
    let vision_models: [String]
    let thinking_models: [String]
    let aliases: [String: String]
    let logged_in: Bool
    let user_name: String

    var endpoint: GatewayEndpoint { GatewayEndpoint(baseURL: "http://\(host):\(port)", key: api_key) }

    func changes(_ settings: AppSettings) throws -> [String: Any] {
        guard let number = Int(settings.port.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...65535).contains(number) else { throw SettingsError("端口号应介于 1 到 65535 之间。") }
        let newModel = settings.model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !newModel.isEmpty else { throw SettingsError("请填写默认模型。") }
        var fields: [String: Any] = [:]
        if number != port { fields["port"] = number }
        if settings.apiKey != api_key { fields["api_key"] = settings.apiKey.trimmingCharacters(in: .whitespacesAndNewlines) }
        if newModel != model { fields["model"] = newModel }
        if settings.sessionReuse != session_reuse { fields["session_reuse"] = settings.sessionReuse }
        if settings.autoMapClaude != auto_map_claude_models { fields["auto_map_claude_models"] = settings.autoMapClaude }
        if settings.passThroughImages != pass_through_images { fields["pass_through_images"] = settings.passThroughImages }
        return fields
    }
}

struct SettingsBridge {
    let python: URL
    let backend: URL
    let config: URL

    func sync(_ payload: [String: Any]? = nil) throws -> SettingsSnapshot {
        let file = backend.appendingPathComponent("settings_bridge.py")
        let helper = FileManager.default.fileExists(atPath: file.path) ? file :
            backend.appendingPathComponent("macos/settings_bridge.py")
        let input = try payload.map { try JSONSerialization.data(withJSONObject: $0) } ?? Data("null".utf8)
        let process = Process()
        process.executableURL = python
        process.arguments = ["-B", "-s", helper.path, backend.path, config.path]
        let stdin = Pipe()
        let stdout = Pipe()
        process.standardInput = stdin
        process.standardOutput = stdout
        process.standardError = FileHandle.nullDevice
        try process.run()
        do {
            try stdin.fileHandleForWriting.write(contentsOf: input)
            try stdin.fileHandleForWriting.close()
        } catch {
            if process.isRunning { process.terminate() }
            throw error
        }
        let data = stdout.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        if let error = try? JSONDecoder().decode([String: String].self, from: data)["error"] {
            throw SettingsError(error)
        }
        guard process.terminationStatus == 0, let view = try? JSONDecoder().decode(SettingsSnapshot.self, from: data)
        else { throw SettingsError("配置助手未返回有效数据，请检查 Python 运行环境。") }
        return view
    }
}

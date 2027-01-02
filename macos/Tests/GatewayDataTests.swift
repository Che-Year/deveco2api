// swiftc macos/{GatewayData,SettingsBridge,Tests/GatewayDataTests}.swift -o /tmp/gateway-tests
import Foundation

@main
enum GatewayDataTests {
    static func main() throws {
        let backend = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let bridge = SettingsBridge(python: backend.appendingPathComponent(".venv/bin/python"),
                                    backend: backend, config: folder.appendingPathComponent("config.toml"))
        let baseline = try bridge.sync()
        var draft = AppSettings()
        draft.model = baseline.model
        draft.port = "45876"
        let fields = try baseline.changes(draft)
        precondition(fields.keys.sorted() == ["port"])
        let edited = try bridge.sync(["fields": fields, "original": baseline.aliases, "aliases": ["claude-test": "demo"]])
        precondition(edited.port == 45876 && edited.aliases["claude-test"] == "demo")
        do {
            _ = try AliasRow.dictionary([AliasRow(name: "x", target: "1"), AliasRow(name: " x", target: "2")])
            fatalError("Duplicate accepted")
        } catch is SettingsError {}
        do {
            _ = try AliasRow.dictionary([AliasRow(name: "a", target: "b"), AliasRow(name: "b", target: "a")])
            fatalError("Cycle accepted")
        } catch is SettingsError {}

        let modelJSON = #"{"data":[{"id":"demo","context_window":8192,"tool_call_mode":false,"thinking_mode":"auto"}]}"#
        let model = try JSONDecoder().decode(ModelsResponse.self, from: Data(modelJSON.utf8)).data[0]
        precondition(model.tools == "不支持" && model.vision == nil && model.thinking == "auto")
        let data = Data("""
        {
          "today":{"date":"2027-01-02","requests":1,"errors":0,"interrupted":0,"usage_reported":1,
                   "input_tokens":3,"cache_read_input_tokens":4,"cache_creation_input_tokens":1,"output_tokens":0},
          "records":[{"seq":1,"finished_at":"2027-01-02T10:00:00","model":"demo","protocol":"openai",
                      "stream":false,"status":"completed","duration_ms":250,"input_estimated":false,
                      "output_estimated":false,"usage":{"prompt_tokens":8,"output_tokens":0}}],
          "trend":[],"models":["demo"]
        }
        """.utf8)
        let record = try JSONDecoder().decode(MonitorSnapshot.self, from: data)
        precondition(record.today.input == 8 && record.records[0].first == "—")
        precondition(record.records[0].usage.output_tokens == 0 && record.records[0].speed == "—")
        print("Gateway editor, model and monitoring checks passed")
    }
}

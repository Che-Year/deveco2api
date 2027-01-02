import Foundation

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

struct GatewayEndpoint: Equatable {
    let baseURL: String
    let key: String

    func request<T: Decodable>(_ path: String, method: String = "GET") async throws -> T {
        guard let url = URL(string: baseURL + path) else { throw URLError(.badURL) }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
        request.httpMethod = method
        request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        request.setValue(key, forHTTPHeaderField: "x-api-key")
        let (data, response) = try await URLSession.shared.data(for: request)
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}

struct ModelsResponse: Decodable {
    struct ModelItem: Decodable, Identifiable {
        let id: String
        let context: String?
        let output: String?
        let tools: String?
        let thinking: String?
        let vision: String?

        private enum Field: String, CodingKey {
            case id, context_window, max_output_tokens, tool_call_mode, thinking_mode, supports_vision
        }

        init(from decoder: Decoder) throws {
            let fields = try decoder.container(keyedBy: Field.self)
            func label(_ field: Field) -> String? {
                if let flag = try? fields.decode(Bool.self, forKey: field) { return flag ? "支持" : "不支持" }
                if let count = try? fields.decode(Int.self, forKey: field) { return count.formatted() }
                if let value = try? fields.decode(String.self, forKey: field), !value.isEmpty { return value }
                return nil
            }
            id = try fields.decode(String.self, forKey: .id)
            context = label(.context_window)
            output = label(.max_output_tokens)
            tools = label(.tool_call_mode)
            thinking = label(.thinking_mode)
            vision = label(.supports_vision)
        }
    }
    let data: [ModelItem]
}

struct MonitorSnapshot: Decodable {
    struct Day: Decodable, Identifiable {
        var id: String { date }
        let date: String
        let requests: Int
        let errors: Int
        let interrupted: Int
        let usage_reported: Int
        let cache_hit_rate: Double?
        let input_tokens: Int
        let cache_read_input_tokens: Int
        let cache_creation_input_tokens: Int
        let output_tokens: Int
        var input: Int { input_tokens + cache_read_input_tokens + cache_creation_input_tokens }
    }

    struct Record: Decodable, Identifiable {
        struct Usage: Decodable {
            let prompt_tokens: Int
            let output_tokens: Int
        }
        var id: Int { seq }
        let seq: Int
        let finished_at: String
        let model: String
        let `protocol`: String
        let stream: Bool
        let status: String
        let error_category: String?
        let ttft_ms: Double?
        let duration_ms: Double?
        let tokens_per_second: Double?
        let input_estimated: Bool?
        let output_estimated: Bool?
        let usage: Usage

        var statusTitle: String {
            switch status {
            case "completed": return "成功"
            case "interrupted": return "中断"
            case "error": return "失败"
            default: return "未知"
            }
        }
        var first: String { ttft_ms.map { String(format: "%.3f s", $0 / 1000) } ?? "—" }
        var elapsed: String { duration_ms.map { String(format: "%.3f s", $0 / 1000) } ?? "—" }
        var speed: String { tokens_per_second.map { String(format: "%.1f t/s", $0) } ?? "—" }
    }

    let today: Day
    let trend: [Day]
    let records: [Record]
    let models: [String]
    let storage_error: String?
}

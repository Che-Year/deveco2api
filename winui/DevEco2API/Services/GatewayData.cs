using System.Text.Json;

namespace DevEco2API.Services;

internal sealed record ModelInfo(string Id, string Context, string MaxOutput, string Image, string Tools, string Thinking);

internal sealed record DayMetrics(string Date, int Requests, int Errors, int Interrupted, long InputTokens,
    long CacheReadInputTokens, long CacheCreationInputTokens, long OutputTokens, double? CacheHitRate, int UsageReported)
{
    public long TotalInput => InputTokens + CacheReadInputTokens + CacheCreationInputTokens;
}

internal sealed record RequestUsage(long PromptTokens, long OutputTokens);

internal sealed record RequestMetrics(long Seq, string FinishedAt, string Protocol, string Model, string Status,
    string? ErrorCategory, bool Stream, double? TtftMs, double? DurationMs, double? TokensPerSecond,
    bool? InputEstimated, bool? OutputEstimated, RequestUsage Usage);

internal sealed record MonitorSnapshot(DayMetrics Today, List<DayMetrics> Trend, List<RequestMetrics> Records,
    string? StorageError);

internal static class GatewayData
{
    private static readonly JsonSerializerOptions Options = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };

    public static MonitorSnapshot ReadMonitor(string json)
    {
        var snapshot = JsonSerializer.Deserialize<MonitorSnapshot>(json, Options);
        if (snapshot is not { Today: not null, Trend: not null, Records: not null }
            || snapshot.Trend.Any(day => day?.Date == null)
            || snapshot.Records.Any(row => row?.Usage == null || row.Model == null || row.Status == null
                || row.FinishedAt == null || row.Protocol == null))
            throw new JsonException("监控数据不完整");
        return snapshot;
    }

    public static List<ModelInfo> ReadModels(string json)
    {
        using var doc = JsonDocument.Parse(json);
        var models = new List<ModelInfo>();
        foreach (var item in doc.RootElement.GetProperty("data").EnumerateArray())
        {
            if (!item.TryGetProperty("id", out var key) || key.ValueKind != JsonValueKind.String
                || string.IsNullOrWhiteSpace(key.GetString())) continue;
            string Field(string name)
            {
                if (!item.TryGetProperty(name, out var field)) return "";
                return field.ValueKind switch
                {
                    JsonValueKind.True => "支持",
                    JsonValueKind.False => "不支持",
                    JsonValueKind.String or JsonValueKind.Number => field.ToString().Trim(),
                    _ => ""
                };
            }
            models.Add(new ModelInfo(key.GetString()!, Field("context_window"), Field("max_output_tokens"),
                Field("supports_vision"), Field("tool_call_mode"), Field("thinking_mode")));
        }
        return models.DistinctBy(model => model.Id).ToList();
    }
}

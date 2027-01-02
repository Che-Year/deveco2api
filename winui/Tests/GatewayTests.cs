using DevEco2API.Services;
using Tomlyn;
using Xunit;

namespace DevEco2API.Tests;

public class GatewayTests
{
    [Fact]
    public void EditingTheModelPreservesConcurrentServerChanges()
    {
        var config = new AppConfigModel();
        var original = UiEditableSettings.From(config);
        var edits = original with { Model = "my-new-model" };
        config.Server.Port = 12345;
        config.Server.ApiKey = "updated";
        config.Deveco.PassThroughImages = true;
        var merged = edits.Merge(original, config);
        Assert.Equal("my-new-model", merged.Model);
        Assert.Equal(12345, merged.Port);
        Assert.Equal("updated", merged.ApiKey);
        Assert.True(merged.PassThroughImages);
    }

    private sealed class StubHandler : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellation)
        {
            Assert.Equal("Bearer", request.Headers.Authorization?.Scheme);
            Assert.Equal("test", request.Headers.Authorization?.Parameter);
            Assert.Equal("test", Assert.Single(request.Headers.GetValues("x-api-key")));
            var json = (request.Method.Method, request.RequestUri!.PathAndQuery) switch
            {
                ("GET", "/api/monitor?days=7") => """{"today":{"requests":2},"trend":[],"records":[]}""",
                ("GET", "/api/monitor?days=30") => """{"today":{},"trend":[{"date":"2027-01-02"}],"records":[]}""",
                ("DELETE", "/api/monitor") => """{"cleared":false}""",
                ("GET", "/v1/models") => """{"data":[{"id":"demo","context_window":1024,"tool_call_mode":false}]}""",
                _ => throw new InvalidOperationException("Unexpected endpoint")
            };
            return Task.FromResult(new HttpResponseMessage { Content = new StringContent(json) });
        }
    }

    [Fact]
    public async Task MonitorAndModelsUseGatewayApiAndReportUnsuccessfulClear()
    {
        var store = new ConfigStore();
        store.Config.Server.ApiKey = "test";
        using var backend = new BackendService(store, new StubHandler());
        Assert.Equal(2, (await backend.FetchMonitorAsync(7, default)).Today.Requests);
        Assert.Equal("2027-01-02", Assert.Single((await backend.FetchMonitorAsync(30, default)).Trend).Date);
        await Assert.ThrowsAsync<IOException>(() => backend.ClearMonitorAsync(default));
        var model = Assert.Single(await backend.FetchModelsAsync(default));
        Assert.Equal("1024", model.Context);
        Assert.Equal("不支持", model.Tools);
        Assert.Empty(model.Image);
    }

    [Theory]
    [InlineData("[deveco.model_aliases]\n\"claude-test\" = \"old\"")]
    [InlineData("model_aliases = { \"claude-test\" = \"old\" }")]
    [InlineData("")]
    public void PatchAliasWithoutReplacingNewerBackendData(string aliases)
    {
        var toml = $"[server]\nport=10000\n[deveco]\nunknown = 42\n{aliases}\n[deveco.auth]\naccess_token = \"fresh\"\n";
        var settings = new UiEditableSettings(12123, "local", "default", true, true, false);
        var changed = ConfigTextPatcher.Apply(toml, settings, new() { ["claude.v2"] = "new" });
        var config = TomlSerializer.Deserialize<AppConfigModel>(changed)!;
        Assert.Equal("new", Assert.Single(config.Deveco.ModelAliases).Value);
        Assert.Equal("fresh", config.Deveco.Auth.AccessToken);
        Assert.Contains("unknown = 42", changed);
        Assert.Equal(12123, config.Server.Port);
        var cleared = ConfigTextPatcher.Apply(changed, settings, new());
        Assert.Empty(TomlSerializer.Deserialize<AppConfigModel>(cleared)!.Deveco.ModelAliases);
    }

    [Fact]
    public void AliasDraftMergesUnrelatedChangesAndRejectsConflicts()
    {
        var draft = new AliasDraft(new() { ["a"] = "old" }, new() { ["a"] = "new" });
        var merged = draft.Merge(new() { ["a"] = "old", ["b"] = "other" });
        Assert.Equal("new", merged["a"]);
        Assert.Equal("other", merged["b"]);
        Assert.Throws<InvalidOperationException>(() => draft.Merge(new() { ["a"] = "third" }));
    }

    [Fact]
    public void PreviewHonoursExplicitAliasesAndRejectsLoopsAndDuplicates()
    {
        var aliases = ModelAliases.Validate([("claude-test", "direct")]);
        Assert.Equal("direct", ModelAliases.Resolve("claude-test", aliases, "default", true));
        Assert.Equal("default", ModelAliases.Resolve("claude-other", aliases, "default", true));
        Assert.Equal("claude-other", ModelAliases.Resolve("claude-other", aliases, "default", false));
        Assert.Throws<ArgumentException>(() => ModelAliases.Validate([("a", "a")]));
        Assert.Throws<ArgumentException>(() => ModelAliases.Validate([("a", "b"), ("b", "a")]));
        Assert.Throws<ArgumentException>(() => ModelAliases.Validate([("a", "x"), (" a ", "y")]));
        Assert.Throws<ArgumentException>(() => ModelAliases.Validate([("a", " ")]));
    }

    [Fact]
    public void MonitorSeparatesCacheAndMissingValues()
    {
        var data = GatewayData.ReadMonitor("""
            {"today":{"input_tokens":10,"cache_read_input_tokens":8,"cache_creation_input_tokens":2,"cache_hit_rate":0.4},
             "trend":[],"records":[{"model":"m","protocol":"openai","finished_at":"2027-01-02T10:15:00","status":"completed","stream":false,"duration_ms":0,"usage":{"output_tokens":0},"output_estimated":false}]}
            """);
        Assert.Equal(20, data.Today.TotalInput);
        Assert.Equal(.4, data.Today.CacheHitRate);
        var row = Assert.Single(data.Records);
        Assert.Null(row.TtftMs);
        Assert.Null(row.TokensPerSecond);
        Assert.Equal(0, row.DurationMs);
        Assert.Equal(0, row.Usage.OutputTokens);
    }
}

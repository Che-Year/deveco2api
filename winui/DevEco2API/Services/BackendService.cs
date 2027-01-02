using System.Diagnostics;
using System.Text.Json;

namespace DevEco2API.Services;

public sealed record BackendStatus(bool LoggedIn, string UserName, int RequestCount, QuotaInfo? Quota, UsageTotals? Usage = null, double? EstimatedHitPercent = null);

/// <summary>本次运行内的 token 用量累计（后端从上游 usage 累加，不是估算），字段同 /api/status 的 usage。</summary>
public sealed record UsageTotals(
    long Requests,
    long UnreportedRequests,
    long InputTokens,
    long OutputTokens,
    long CacheReadInputTokens,
    long CacheCreationInputTokens,
    long TotalTokens);

/// <summary>上游用量配额（后端已统一为 UTC→本地时区，字段同 /api/status 的 quota）。</summary>
public sealed record QuotaPeriod(
    int? PeriodHours,
    string? ResetTime,
    long Total,
    long Used,
    long Remaining,
    double PercentLeft);

public sealed record QuotaInfo(string Primary, QuotaPeriod Period, string? StaleAt = null);

/// <summary>
/// Supervises the bundled headless Python backend (PyInstaller onedir build of main.py):
/// start/stop, stdout+stderr log capture, health probing, status/model queries and login.
/// </summary>
public sealed class BackendService : IDisposable
{
    private readonly ConfigStore _store;
    private readonly HttpClient _http;
    private Process? _process;
    private Process? _loginProcess;
    private bool _intentionalStop;
    private bool _disposed;

    public BackendService(ConfigStore store) : this(store, new HttpClientHandler { UseProxy = false }) { }

    internal BackendService(ConfigStore store, HttpMessageHandler handler)
    {
        _store = store;
        _http = new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan };
    }

    public bool IsRunning { get; private set; }
    public bool IsStarting { get; private set; }
    public int Port => _store.Config.Server.Port;
    public string BaseUrl => _store.BaseUrl;

    /// <summary>Raised from background reader threads with one complete log line.</summary>
    public event Action<string>? LogReceived;
    /// <summary>May be raised from a background thread; UI callers must marshal to their dispatcher.</summary>
    public event Action? StateChanged;

    private void Log(string line) => LogReceived?.Invoke(line);
    private void RaiseState() => StateChanged?.Invoke();

    public string? FindBackendExecutable()
    {
        var fromEnv = Environment.GetEnvironmentVariable("DEVECO2API_BACKEND");
        if (!string.IsNullOrWhiteSpace(fromEnv) && File.Exists(fromEnv)) return fromEnv;

        var baseDir = AppContext.BaseDirectory;
        foreach (var relative in new[]
                 {
                     Path.Combine("backend", "DevEco2API-Backend.exe"),
                     "DevEco2API-Backend.exe",
                 })
        {
            var candidate = Path.Combine(baseDir, relative);
            if (File.Exists(candidate)) return candidate;
        }

        // Development fallback: walk up from bin/... to the repository root and use dist/.
        var dir = new DirectoryInfo(baseDir);
        for (var i = 0; i < 12 && dir != null; i++, dir = dir.Parent)
        {
            var candidate = Path.Combine(dir.FullName, "dist", "DevEco2API-Backend", "DevEco2API-Backend.exe");
            if (File.Exists(candidate)) return candidate;
        }
        return null;
    }

    private ProcessStartInfo BuildStartInfo(string exe, bool login)
    {
        var psi = new ProcessStartInfo
        {
            FileName = exe,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            WorkingDirectory = _store.ConfigDirectory,
        };
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        psi.ArgumentList.Add("--config");
        psi.ArgumentList.Add(_store.ConfigPath);
        if (login)
        {
            psi.ArgumentList.Add("--force-login");
        }
        else
        {
            psi.ArgumentList.Add("--lazy-auth");
        }
        return psi;
    }

    private void AttachLogPipes(Process process)
    {
        process.OutputDataReceived += (_, e) =>
        {
            if (e.Data != null) Log(e.Data);
        };
        process.ErrorDataReceived += (_, e) =>
        {
            if (e.Data != null) Log(e.Data);
        };
    }

    public async Task<(bool ok, string message)> StartAsync()
    {
        if (IsRunning) return (true, "服务已在运行");
        if (IsStarting) return (false, "服务正在启动");

        IsStarting = true;
        RaiseState();
        try
        {
            var exe = FindBackendExecutable();
            if (exe == null)
            {
                IsStarting = false;
                RaiseState();
                return (false, "未找到后端程序 DevEco2API-Backend.exe（应位于程序目录的 backend 文件夹）");
            }

            if (_process != null)
            {
                _intentionalStop = true;
                try { _process.Kill(entireProcessTree: true); } catch { }
                _process = null;
                _intentionalStop = false;
            }

            var psi = BuildStartInfo(exe, login: false);
            var proc = new Process { StartInfo = psi, EnableRaisingEvents = true };
            AttachLogPipes(proc);
            proc.Exited += (_, _) =>
            {
                if (_intentionalStop || _disposed) return;
                var code = -1;
                try { code = proc.ExitCode; } catch { }
                Log($"后端进程已退出（退出码 {code}）");
                if (ReferenceEquals(_process, proc))
                {
                    _process = null;
                    IsRunning = false;
                    IsStarting = false;
                    RaiseState();
                }
            };

            _process = proc;
            Log($"正在启动 DevEco2API ({BaseUrl}) ...");
            proc.Start();
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();

            var deadline = DateTime.UtcNow.AddSeconds(30);
            while (DateTime.UtcNow < deadline)
            {
                if (proc.HasExited)
                {
                    var code = -1;
                    try { code = proc.ExitCode; } catch { }
                    IsStarting = false;
                    IsRunning = false;
                    if (ReferenceEquals(_process, proc)) _process = null;
                    RaiseState();
                    return (false, $"后端进程提前退出（退出码 {code}），请查看运行日志");
                }
                try
                {
                    using var cts = new CancellationTokenSource(TimeSpan.FromMilliseconds(1200));
                    using var resp = await _http.GetAsync($"{BaseUrl}/health", cts.Token).ConfigureAwait(false);
                    if (resp.IsSuccessStatusCode)
                    {
                        IsRunning = true;
                        IsStarting = false;
                        RaiseState();
                        Log($"服务已就绪: {BaseUrl} (OpenAI & Anthropic)");
                        return (true, "服务已启动");
                    }
                }
                catch
                {
                    // Not up yet; keep polling.
                }
                await Task.Delay(300).ConfigureAwait(false);
            }

            _intentionalStop = true;
            try { proc.Kill(entireProcessTree: true); } catch { }
            _intentionalStop = false;
            if (ReferenceEquals(_process, proc)) _process = null;
            IsStarting = false;
            IsRunning = false;
            RaiseState();
            return (false, "启动超时（30 秒内未通过健康检查），请查看运行日志");
        }
        catch (Exception ex)
        {
            IsStarting = false;
            IsRunning = false;
            RaiseState();
            return (false, $"启动失败: {ex.Message}");
        }
    }

    public async Task StopAsync()
    {
        if (!IsRunning && !IsStarting && _process == null)
        {
            RaiseState();
            return;
        }
        Log("正在停止服务...");
        _intentionalStop = true;
        try
        {
            if (_process != null)
            {
                try { _process.Kill(entireProcessTree: true); } catch { }
                try
                {
                    using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(3));
                    await _process.WaitForExitAsync(cts.Token).ConfigureAwait(false);
                }
                catch { }
                _process.Dispose();
            }
        }
        finally
        {
            _process = null;
            IsRunning = false;
            IsStarting = false;
            _intentionalStop = false;
        }
        RaiseState();
        Log("服务已停止");
        await Task.CompletedTask;
    }

    public async Task<BackendStatus?> FetchStatusAsync(bool refreshQuota = false)
    {
        try
        {
            // 配额刷新要打上游，给更宽松的超时
            var timeoutMs = refreshQuota ? 15000 : 1800;
            using var cts = new CancellationTokenSource(TimeSpan.FromMilliseconds(timeoutMs));
            var url = refreshQuota ? $"{BaseUrl}/api/status?refresh_quota=true" : $"{BaseUrl}/api/status";
            using var resp = await _http.GetAsync(url, cts.Token).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode) return null;
            var json = await resp.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            var loggedIn = root.TryGetProperty("logged_in", out var l) && l.ValueKind == JsonValueKind.True;
            var userName = root.TryGetProperty("user_name", out var n) && n.ValueKind == JsonValueKind.String
                ? n.GetString() ?? ""
                : "";
            var count = 0;
            if (root.TryGetProperty("request_count", out var c) && c.TryGetInt32(out var parsed)) count = parsed;
            double? estimate = root.TryGetProperty("estimated_hit_percent", out var hit)
                && hit.ValueKind == JsonValueKind.Number ? hit.GetDouble() : null;
            return new BackendStatus(loggedIn, userName, count, ParseQuota(root), ParseUsage(root), estimate);
        }
        catch
        {
            return null;
        }
    }

    private static QuotaInfo? ParseQuota(JsonElement root)
    {
        if (!root.TryGetProperty("quota", out var quota) || quota.ValueKind != JsonValueKind.Object)
            return null;
        if (!quota.TryGetProperty("primary", out var primaryEl) || primaryEl.ValueKind != JsonValueKind.String)
            return null;
        if (!quota.TryGetProperty("periods", out var periods) || periods.ValueKind != JsonValueKind.Object)
            return null;

        var primary = primaryEl.GetString() ?? "";
        JsonElement block;
        if (!periods.TryGetProperty(primary, out block))
        {
            // primary 不存在时退回第一个已启用的周期
            using var e = periods.EnumerateObject().GetEnumerator();
            if (!e.MoveNext()) return null;
            primary = e.Current.Name;
            block = e.Current.Value;
        }
        if (block.ValueKind != JsonValueKind.Object) return null;

        long Num(string name, long fallback = 0)
        {
            if (block.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number)
            {
                if (v.TryGetInt64(out var i)) return i;
                if (v.TryGetDouble(out var d)) return (long)d;
            }
            return fallback;
        }

        int? hours = null;
        if (block.TryGetProperty("period_hours", out var h) && h.ValueKind == JsonValueKind.Number && h.TryGetInt32(out var hv))
            hours = hv;
        var reset = block.TryGetProperty("reset_time", out var r) && r.ValueKind == JsonValueKind.String
            ? r.GetString()
            : null;
        double percent = 0;
        if (block.TryGetProperty("percent_left", out var p) && p.ValueKind == JsonValueKind.Number && p.TryGetDouble(out var pv))
            percent = pv;

        var staleAt = quota.TryGetProperty("stale", out var stale) && stale.ValueKind == JsonValueKind.True
            && quota.TryGetProperty("updated_at", out var updated) ? updated.GetString() : null;
        return new QuotaInfo(primary, new QuotaPeriod(hours, reset, Num("total"), Num("used"), Num("remaining"), percent), staleAt);
    }

    private static UsageTotals? ParseUsage(JsonElement root)
    {
        if (!root.TryGetProperty("usage", out var usage) || usage.ValueKind != JsonValueKind.Object)
            return null;

        long Num(string name)
        {
            if (!usage.TryGetProperty(name, out var v) || v.ValueKind != JsonValueKind.Number) return 0;
            if (v.TryGetInt64(out var i)) return Math.Max(0, i);
            if (v.TryGetDouble(out var d)) return Math.Max(0, (long)d);
            return 0;
        }

        var input = Num("input_tokens");
        var output = Num("output_tokens");
        // total_tokens 缺省时用「输入 + 输出」补齐（= 上游 prompt_tokens + completion_tokens）
        var total = usage.TryGetProperty("total_tokens", out var t) && t.ValueKind == JsonValueKind.Number ? Num("total_tokens") : input + output;
        return new UsageTotals(
            Num("requests"),
            Num("unreported_requests"),
            input,
            output,
            Num("cache_read_input_tokens"),
            Num("cache_creation_input_tokens"),
            total);
    }

    private async Task<string> QueryAsync(HttpMethod method, string path, CancellationToken cancellation, int seconds = 8)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        cts.CancelAfter(TimeSpan.FromSeconds(seconds));
        using var request = new HttpRequestMessage(method, BaseUrl + path);
        var key = _store.Config.Server.ApiKey;
        request.Headers.TryAddWithoutValidation("Authorization", $"Bearer {key}");
        request.Headers.TryAddWithoutValidation("x-api-key", key);
        using var response = await _http.SendAsync(request, cts.Token).ConfigureAwait(false);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
    }

    internal async Task<List<ModelInfo>> FetchModelsAsync(CancellationToken cancellation)
    {
        var json = await QueryAsync(HttpMethod.Get, "/v1/models", cancellation, 30).ConfigureAwait(false);
        return GatewayData.ReadModels(json);
    }

    internal async Task<MonitorSnapshot> FetchMonitorAsync(int days, CancellationToken cancellation)
    {
        var json = await QueryAsync(HttpMethod.Get, $"/api/monitor?days={days}", cancellation).ConfigureAwait(false);
        return GatewayData.ReadMonitor(json);
    }

    internal async Task ClearMonitorAsync(CancellationToken cancellation)
    {
        var json = await QueryAsync(HttpMethod.Delete, "/api/monitor", cancellation).ConfigureAwait(false);
        using var doc = JsonDocument.Parse(json);
        if (!doc.RootElement.GetProperty("cleared").GetBoolean())
            throw new IOException("清空失败，请检查本地存储。");
    }

    public async Task<int> RunLoginAsync()
    {
        if (_loginProcess != null)
            throw new InvalidOperationException("已有登录流程正在进行");
        var exe = FindBackendExecutable()
                  ?? throw new FileNotFoundException("未找到后端程序 DevEco2API-Backend.exe");
        var psi = BuildStartInfo(exe, login: true);
        var proc = new Process { StartInfo = psi, EnableRaisingEvents = true };
        AttachLogPipes(proc);
        _loginProcess = proc;
        try
        {
            proc.Start();
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();
            await proc.WaitForExitAsync().ConfigureAwait(false);
            return proc.ExitCode;
        }
        finally
        {
            if (ReferenceEquals(_loginProcess, proc)) _loginProcess = null;
            try { proc.Dispose(); } catch { }
        }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _intentionalStop = true;
        try
        {
            if (_process != null && !_process.HasExited)
                _process.Kill(entireProcessTree: true);
        }
        catch { }
        try
        {
            if (_loginProcess != null && !_loginProcess.HasExited)
                _loginProcess.Kill(entireProcessTree: true);
        }
        catch { }
        _http.Dispose();
    }
}

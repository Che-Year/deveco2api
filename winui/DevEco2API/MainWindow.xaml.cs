using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using DevEco2API.Services;
using Microsoft.UI;
using Microsoft.UI.Composition.SystemBackdrops;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Windows.ApplicationModel.DataTransfer;
using Windows.Graphics;
using Windows.UI;

namespace DevEco2API;

public sealed partial class MainWindow : Window
{
    private static readonly Regex AnsiRegex = new(@"\x1B\[[0-9;?]*[ -/]*[@-~]", RegexOptions.Compiled);

    private readonly ConfigStore _store = new();
    private readonly BackendService _backend;
    private readonly StringBuilder _log = new();
    private readonly DispatcherTimer _statusTimer;
    private bool _suppressEvents;
    private bool _pollingStatus;
    private bool _saving;
    private bool _loginInProgress;
    private bool _configReadOnlyNoticeShown;
    private bool _hasUpstreamModels;
    private string _lastUserName = "";
    private bool _lastLoggedIn;

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hwnd);

    public MainWindow()
    {
        InitializeComponent();
        _backend = new BackendService(_store);
        _backend.LogReceived += OnBackendLog;
        _backend.StateChanged += OnBackendStateChanged;

        try
        {
            _store.LoadOrCreate();
        }
        catch (Exception ex)
        {
            AppendLogLine("读取配置失败: " + ex.Message);
        }

        ConfigureWindow();
        LoadConfigIntoUi();
        if (_store.IsReadOnly)
        {
            EnterConfigReadOnlyMode();
        }
        else
        {
            // If the ZIP folder was moved while autostart is enabled, refresh the registry
            // path to the UI executable that is actually running now.
            var uiExe = ResolveUiExecutablePath();
            if (_store.RefreshLaunchAtLoginPathIfEnabled(uiExe))
            {
                AppendLogLine($"已更新开机自启路径: {uiExe}");
            }
        }

        _statusTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2.5) };
        _statusTimer.Tick += StatusTimer_Tick;
        _statusTimer.Start();
        Closed += MainWindow_Closed;

        AppendLogLine($"工作配置: {_store.ConfigPath}");
        if (!_store.IsReadOnly && _store.Prefs.AutoStart)
        {
            _ = StartServiceAsync();
        }
        else
        {
            UpdateServiceState();
        }
    }

    // ------------------------------------------------------------------
    // Window chrome / layout
    // ------------------------------------------------------------------
    private void ConfigureWindow()
    {
        try
        {
            SystemBackdrop = new MicaBackdrop { Kind = MicaKind.Base };
            RootGrid.Background = new SolidColorBrush(Colors.Transparent);
        }
        catch
        {
            RootGrid.Background = new SolidColorBrush(Color.FromArgb(255, 244, 245, 248));
        }

        try
        {
            ExtendsContentIntoTitleBar = true;
            SetTitleBar(AppTitleBar);
            if (AppWindowTitleBar.IsCustomizationSupported())
            {
                var tb = AppWindow.TitleBar;
                tb.ButtonBackgroundColor = Colors.Transparent;
                tb.ButtonInactiveBackgroundColor = Colors.Transparent;
                tb.ButtonHoverBackgroundColor = Color.FromArgb(20, 0, 0, 0);
                tb.ButtonPressedBackgroundColor = Color.FromArgb(35, 0, 0, 0);
                tb.ButtonForegroundColor = Color.FromArgb(255, 40, 42, 46);
                tb.ButtonInactiveForegroundColor = Color.FromArgb(255, 130, 132, 138);
            }
        }
        catch
        {
            // Keep the default title bar if custom chrome is unavailable.
        }

        try
        {
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(this);
            var dpi = GetDpiForWindow(hwnd);
            var scale = Math.Max(1.0, dpi / 96.0);
            AppWindow.SetIcon(Path.Combine(AppContext.BaseDirectory, "Assets", "AppIcon.ico"));
            var area = DisplayArea.GetFromWindowId(AppWindow.Id, DisplayAreaFallback.Primary);
            var work = area.WorkArea;
            var width = Math.Min((int)(1040 * scale), Math.Max(640, work.Width - 48));
            var height = Math.Min((int)(1000 * scale), Math.Max(640, work.Height - 48));
            var x = work.X + Math.Max(0, (work.Width - width) / 2);
            var y = work.Y + Math.Max(0, (work.Height - height) / 2);
            AppWindow.MoveAndResize(new RectInt32(x, y, width, height));

            AppWindow.Changed += (_, args) =>
            {
                if (!args.DidSizeChange) return;
                try
                {
                    var hwnd2 = WinRT.Interop.WindowNative.GetWindowHandle(this);
                    var s = Math.Max(1.0, GetDpiForWindow(hwnd2) / 96.0);
                    var size = AppWindow.Size;
                    var minW = (int)(500 * s);
                    var minH = (int)(560 * s);
                    if (size.Width < minW || size.Height < minH)
                    {
                        AppWindow.Resize(new SizeInt32(Math.Max(size.Width, minW), Math.Max(size.Height, minH)));
                    }
                }
                catch { }
            };
        }
        catch
        {
            // Sizing is a convenience; a failure here must not block startup.
        }
    }

    private void MainWindow_Closed(object sender, WindowEventArgs args)
    {
        _statusTimer.Stop();
        _backend.LogReceived -= OnBackendLog;
        _backend.StateChanged -= OnBackendStateChanged;
        _backend.Dispose();
    }

    private void LoadConfigIntoUi()
    {
        _suppressEvents = true;
        try
        {
            var c = _store.Config;
            PortBox.Text = c.Server.Port.ToString();
            ApiKeyBox.Text = c.Server.ApiKey;
            ModelBox.Text = c.Deveco.Model;
            SessionReuseCheck.IsChecked = c.Deveco.SessionReuse;
            AutoMapCheck.IsChecked = c.Deveco.AutoMapClaudeModels;
            PassThroughImagesCheck.IsChecked = c.Deveco.PassThroughImages;
            AutoStartCheck.IsChecked = _store.Prefs.AutoStart;
            LaunchAtLoginCheck.IsChecked = _store.IsLaunchAtLoginEnabled();
            ProtocolCombo.SelectedIndex = _store.Prefs.ProtocolMode == "openai" ? 1 : 0;
            ServiceToggle.IsOn = false;
        }
        finally
        {
            _suppressEvents = false;
        }
        ApplyProtocolTexts();
        UpdateAccountFromConfig();
        FooterText.Text = $"配置保存在 {_store.ConfigPath} · 图片透传开启后，还需在客户端模型设置中启用图片输入";
    }

    private static string ResolveUiExecutablePath()
    {
        // Explicitly resolve the actual UI apphost in this build directory instead of relying
        // on Environment.ProcessPath (which can point at a bootstrapper/launcher in other setups).
        var appHost = Path.Combine(AppContext.BaseDirectory, "DevEco2API.exe");
        if (File.Exists(appHost)) return Path.GetFullPath(appHost);
        try
        {
            var main = Process.GetCurrentProcess().MainModule?.FileName ?? "";
            if (!string.IsNullOrWhiteSpace(main) && File.Exists(main)) return Path.GetFullPath(main);
        }
        catch { }
        return "";
    }

    private void EnterConfigReadOnlyMode()
    {
        _suppressEvents = true;
        try
        {
            ServiceToggle.IsEnabled = false;
            SaveButton.IsEnabled = false;
            RandomKeyButton.IsEnabled = false;
            LoginButton.IsEnabled = false;
            PortBox.IsEnabled = false;
            ApiKeyBox.IsEnabled = false;
            ModelBox.IsEnabled = false;
            ModelDropDownButton.IsEnabled = false;
            SessionReuseCheck.IsEnabled = false;
            AutoMapCheck.IsEnabled = false;
            PassThroughImagesCheck.IsEnabled = false;
            AutoStartCheck.IsEnabled = false;
            LaunchAtLoginCheck.IsEnabled = false;
            ProtocolCombo.IsEnabled = false;
        }
        finally
        {
            _suppressEvents = false;
        }
        SetAccountUi(false, "");
        AccountText.Text = "配置读取失败（只读模式）";
        FooterText.Text = $"配置文件无法解析，当前为只读模式（原文件未被修改）：{_store.ConfigPath}";
        AppendLogLine("配置文件无法解析，已进入只读模式：原文件未被修改。请修复或备份后重新启动 DevEco2API。");
        if (RootGrid.IsLoaded)
            ShowConfigReadOnlyNotice();
        else
            RootGrid.Loaded += ShowConfigReadOnlyNoticeOnce;
    }

    private void ShowConfigReadOnlyNoticeOnce(object sender, RoutedEventArgs e)
    {
        RootGrid.Loaded -= ShowConfigReadOnlyNoticeOnce;
        ShowConfigReadOnlyNotice();
    }

    private async void ShowConfigReadOnlyNotice()
    {
        if (_configReadOnlyNoticeShown) return;
        _configReadOnlyNoticeShown = true;
        await ShowMessageAsync(
            "配置文件读取失败",
            $"无法解析配置文件：\n{_store.ConfigPath}\n\n已进入只读模式，原有文件不会被覆盖，也不会启动本地服务。\n请修复该文件，或将它备份后删除，再重新启动 DevEco2API。\n\n错误：{_store.LoadError}");
    }

    private void ApplyProtocolTexts()
    {
        var openai = _store.Prefs.ProtocolMode == "openai";
        var baseUrl = _store.BaseUrl;
        UrlBox.Text = openai ? baseUrl + "/v1" : baseUrl;
        UrlLabel.Text = openai
            ? "请求地址 / Base URL（OpenAI 模式已自动补 /v1）"
            : "请求地址 / Base URL（Anthropic 模式，粘贴到 ccswitch）";
        ProtocolHint.Text = openai
            ? "提示：OpenAI 模式已自动补上 /v1，客户端会请求 /v1/chat/completions。"
            : "提示：Anthropic 模式不带 /v1，Claude Code / ccswitch 会自动请求 /v1/messages。";
    }

    private void UpdateAccountFromConfig()
    {
        var auth = _store.Config.Deveco.Auth;
        var logged = !string.IsNullOrEmpty(auth.AccessToken);
        _lastLoggedIn = logged;
        _lastUserName = auth.UserName;
        SetAccountUi(logged, auth.UserName);
    }

    private void SetAccountUi(bool loggedIn, string userName)
    {
        if (loggedIn)
        {
            AccountText.Text = string.IsNullOrWhiteSpace(userName) ? "已登录华为账号" : $"已登录：{userName}";
            AccountText.Foreground = new SolidColorBrush(Color.FromArgb(255, 31, 138, 59));
            AccountIcon.Glyph = "\uE73E";
            AccountIcon.Foreground = new SolidColorBrush(Color.FromArgb(255, 31, 138, 59));
            LoginButton.Content = "重新登录";
        }
        else
        {
            AccountText.Text = "未登录华为账号";
            AccountText.Foreground = new SolidColorBrush(Color.FromArgb(255, 194, 116, 10));
            AccountIcon.Glyph = "\uE7BA";
            AccountIcon.Foreground = new SolidColorBrush(Color.FromArgb(255, 194, 116, 10));
            LoginButton.Content = "登录华为账号";
        }
    }

    private void SetStatus(string text, Color foreground, Color pill)
    {
        StatusText.Text = text;
        StatusText.Foreground = new SolidColorBrush(foreground);
        StatusDot.Fill = new SolidColorBrush(foreground);
        StatusPill.Background = new SolidColorBrush(pill);
    }

    private void UpdateServiceState()
    {
        var running = _backend.IsRunning;
        var starting = _backend.IsStarting;
        _suppressEvents = true;
        try
        {
            ServiceToggle.IsOn = running || starting;
        }
        finally
        {
            _suppressEvents = false;
        }
        if (running)
            SetStatus("运行中", Color.FromArgb(255, 31, 138, 59), Color.FromArgb(255, 229, 246, 233));
        else if (starting)
            SetStatus("启动中", Color.FromArgb(255, 178, 94, 9), Color.FromArgb(255, 255, 240, 222));
        else
            SetStatus("已停止", Color.FromArgb(255, 110, 110, 115), Color.FromArgb(255, 233, 235, 240));
    }

    private void OnBackendStateChanged()
    {
        DispatcherQueue.TryEnqueue(UpdateServiceState);
    }

    // ------------------------------------------------------------------
    // Service toggle / save / poll
    // ------------------------------------------------------------------
    private async void ServiceToggle_Toggled(object sender, RoutedEventArgs e)
    {
        if (_suppressEvents) return;
        if (_store.IsReadOnly)
        {
            _suppressEvents = true;
            try { ServiceToggle.IsOn = false; } finally { _suppressEvents = false; }
            return;
        }
        if (ServiceToggle.IsOn)
            await StartServiceAsync();
        else
            await StopServiceAsync();
    }

    private async Task StartServiceAsync()
    {
        if (_store.IsReadOnly) return;
        if (_backend.IsRunning || _backend.IsStarting) return;
        try
        {
            var (ok, message) = await _backend.StartAsync();
            if (!ok)
            {
                AppendLogLine(message);
                await ShowMessageAsync("启动失败", message);
            }
        }
        catch (Exception ex)
        {
            AppendLogLine("启动失败: " + ex.Message);
        }
        UpdateServiceState();
    }

    private async Task StopServiceAsync()
    {
        try
        {
            await _backend.StopAsync();
        }
        catch (Exception ex)
        {
            AppendLogLine("停止失败: " + ex.Message);
        }
        UpdateServiceState();
    }

    private async void SaveButton_Click(object sender, RoutedEventArgs e)
    {
        await SaveSettingsAndRestartAsync();
    }

    private async Task SaveSettingsAndRestartAsync()
    {
        if (_saving) return;
        if (_store.IsReadOnly)
        {
            await ShowMessageAsync("只读模式", "配置文件无法解析，当前不能保存。请修复或备份后删除配置文件，再重新启动 DevEco2API。");
            return;
        }
        if (!int.TryParse(PortBox.Text.Trim(), out var port) || port < 1 || port > 65535)
        {
            await ShowMessageAsync("配置错误", $"端口号无效: {PortBox.Text}");
            return;
        }

        var model = string.IsNullOrWhiteSpace(ModelBox.Text) ? ConfigDefaults.DefaultModel : ModelBox.Text.Trim();
        var edits = new UiEditableSettings(
            port,
            ApiKeyBox.Text.Trim(),
            model,
            SessionReuseCheck.IsChecked == true,
            AutoMapCheck.IsChecked == true,
            PassThroughImagesCheck.IsChecked == true);

        _saving = true;
        SaveButton.IsEnabled = false;
        try
        {
            // Stop the backend first so any token refresh it made is flushed to config.toml
            // before we re-read the latest file and patch only the UI-owned keys.
            var wasActive = _backend.IsRunning || _backend.IsStarting;
            if (wasActive) await _backend.StopAsync();

            var saved = _store.SaveUiSettings(edits);
            // 旧默认模型（如 1017）保存时会迁移为新默认，同步回输入框显示
            ModelBox.Text = saved.Deveco.Model;
            _store.Prefs.AutoStart = AutoStartCheck.IsChecked == true;
            _store.Prefs.ProtocolMode = ProtocolCombo.SelectedItem is ComboBoxItem { Tag: string tag } && tag == "openai"
                ? "openai"
                : "anthropic";
            _store.SavePrefs();
            ApplyProtocolTexts();
            AppendLogLine(
                $"配置已保存 (model={saved.Deveco.Model}, port={saved.Server.Port}, " +
                $"session_reuse={saved.Deveco.SessionReuse}, pass_through_images={saved.Deveco.PassThroughImages})；正在重启本地服务使设置生效...");
            await StartServiceAsync();
        }
        catch (Exception ex)
        {
            AppendLogLine("保存配置失败: " + ex.Message);
            await ShowMessageAsync("保存失败", ex.Message);
            if (_store.IsReadOnly) EnterConfigReadOnlyMode();
        }
        finally
        {
            _saving = false;
            SaveButton.IsEnabled = !_store.IsReadOnly;
        }
    }

    private async void AutoStartCheck_Click(object sender, RoutedEventArgs e)
    {
        if (_store.IsReadOnly) return;
        _store.Prefs.AutoStart = AutoStartCheck.IsChecked == true;
        _store.SavePrefs();
        await Task.CompletedTask;
    }

    private async void LaunchAtLoginCheck_Click(object sender, RoutedEventArgs e)
    {
        if (_store.IsReadOnly) return;
        var desired = LaunchAtLoginCheck.IsChecked == true;
        var (ok, message) = _store.SetLaunchAtLogin(desired, ResolveUiExecutablePath());
        AppendLogLine(message);
        if (!ok)
        {
            _suppressEvents = true;
            try
            {
                LaunchAtLoginCheck.IsChecked = _store.IsLaunchAtLoginEnabled();
            }
            finally
            {
                _suppressEvents = false;
            }
            await ShowMessageAsync("开机自启", message);
        }
    }

    private async void StatusTimer_Tick(object? sender, object e)
    {
        if (!_backend.IsRunning || _pollingStatus) return;
        _pollingStatus = true;
        try
        {
            var status = await _backend.FetchStatusAsync();
            if (status == null) return;
            _lastLoggedIn = status.LoggedIn;
            _lastUserName = status.UserName;
            SetAccountUi(status.LoggedIn, status.UserName);
            UpdateQuotaUi(status.LoggedIn ? status.Quota : null);
            UpdateUsageUi(status.Usage, status.EstimatedHitPercent);
            if (status.RequestCount > 0)
            {
                RequestCountText.Text = $"本次运行已转发 {status.RequestCount} 次请求";
                RequestCountText.Visibility = Visibility.Visible;
            }
            else
            {
                RequestCountText.Visibility = Visibility.Collapsed;
            }
        }
        finally
        {
            _pollingStatus = false;
        }
    }

    /// <summary>根据后端返回的配额刷新用量卡片；无数据或未登录时隐藏。</summary>
    private void UpdateQuotaUi(QuotaInfo? quota)
    {
        if (quota?.Period is null)
        {
            QuotaSection.Visibility = Visibility.Collapsed;
            return;
        }
        var p = quota.Period;
        QuotaSection.Visibility = Visibility.Visible;
        QuotaPercentText.Text = $"{p.PercentLeft:0.0}% 剩余";
        QuotaPercentText.Foreground = new SolidColorBrush(QuotaColor(p.PercentLeft));
        QuotaBar.Value = Math.Clamp(p.PercentLeft, 0, 100);
        QuotaBar.Foreground = new SolidColorBrush(QuotaColor(p.PercentLeft));
        QuotaUsedText.Text = $"{FormatTokens(p.Used)} / {FormatTokens(p.Total)}";

        var label = quota.Primary switch
        {
            "hourly" => "每日额度",
            "weekly" => "每周额度",
            "monthly" => "每月额度",
            _ => "额度",
        };
        if (quota.StaleAt is not null) label += $" · 上次更新 {quota.StaleAt}";
        QuotaResetText.Text = string.IsNullOrWhiteSpace(p.ResetTime)
            ? label
            : $"{label} · 重置：{p.ResetTime}";
    }

    /// <summary>根据后端返回的 usage 刷新用量统计卡片；无数据时隐藏（旧后端没有该字段）。</summary>
    private void UpdateUsageUi(UsageTotals? usage, double? estimatedHitPercent)
    {
        if (usage is null)
        {
            UsageSection.Visibility = Visibility.Collapsed;
            return;
        }
        UsageSection.Visibility = Visibility.Visible;
        UsagePrefixText.Visibility = estimatedHitPercent.HasValue ? Visibility.Visible : Visibility.Collapsed;
        UsagePrefixText.Text = $"最近请求前缀复用（估算）  ~{estimatedHitPercent:F1}%";
        CacheReadNote.Visibility = usage.CacheReadInputTokens > 0 ? Visibility.Collapsed : Visibility.Visible;
        CacheWriteNote.Visibility = usage.CacheCreationInputTokens > 0 ? Visibility.Collapsed : Visibility.Visible;
        UsageTotalText.Text = FormatTokenCount(usage.TotalTokens);
        UsageInputText.Text = FormatTokenCount(usage.InputTokens);
        UsageOutputText.Text = FormatTokenCount(usage.OutputTokens);
        UsageCacheReadText.Text = FormatTokenCount(usage.CacheReadInputTokens);
        UsageCacheCreateText.Text = FormatTokenCount(usage.CacheCreationInputTokens);
        UsageRequestsText.Text = usage.UnreportedRequests > 0
            ? $"已统计 {usage.Requests} 次 · 未上报 {usage.UnreportedRequests} 次"
            : $"已统计 {usage.Requests} 次";
    }

    /// <summary>用量统计卡片里的数值：小于 100 万显示精确值（带千分位），大数字才缩写为 m / b。</summary>
    private static string FormatTokenCount(long value)
    {
        return value >= 1_000_000 ? FormatTokens(value) : value.ToString("N0", System.Globalization.CultureInfo.InvariantCulture);
    }

    /// <summary>剩余不足 3% 红色、不足 10% 橙色，其余使用强调蓝。</summary>
    private static Color QuotaColor(double percentLeft)
    {
        if (percentLeft <= 3) return Color.FromArgb(255, 209, 52, 56);
        if (percentLeft <= 10) return Color.FromArgb(255, 194, 116, 10);
        return Color.FromArgb(255, 47, 111, 237);
    }

    /// <summary>按客户端口径把 token 数换算为 m / b 单位。</summary>
    private static string FormatTokens(long value)
    {
        var millions = value / 1_000_000.0;
        return millions >= 1000
            ? $"{millions / 1000:0.0}b"
            : $"{millions:0.0}m";
    }

    private async void RefreshQuotaButton_Click(object sender, RoutedEventArgs e)
    {
        if (!_backend.IsRunning)
        {
            AppendLogLine("请先开启服务后再刷新用量");
            return;
        }
        RefreshQuotaButton.IsEnabled = false;
        try
        {
            var status = await _backend.FetchStatusAsync(refreshQuota: true);
            if (status == null)
            {
                AppendLogLine("刷新用量失败：后端无响应");
                return;
            }
            UpdateQuotaUi(status.LoggedIn ? status.Quota : null);
            UpdateUsageUi(status.Usage, status.EstimatedHitPercent);
        }
        catch (Exception ex)
        {
            AppendLogLine("刷新用量失败: " + ex.Message);
        }
        finally
        {
            RefreshQuotaButton.IsEnabled = true;
        }
    }

    private void OnBackendLog(string line)
    {
        DispatcherQueue.TryEnqueue(() => AppendLogLine(line));
    }

    // ------------------------------------------------------------------
    // Clipboard / protocol / models
    // ------------------------------------------------------------------
    private async void CopyUrlButton_Click(object sender, RoutedEventArgs e)
        => await CopyWithFeedbackAsync(UrlBox.Text, CopyUrlText);

    private async void CopyKeyButton_Click(object sender, RoutedEventArgs e)
        => await CopyWithFeedbackAsync(ApiKeyBox.Text, CopyKeyText);

    private async void CopyModelButton_Click(object sender, RoutedEventArgs e)
        => await CopyWithFeedbackAsync(ModelBox.Text, CopyModelText);

    private async Task CopyWithFeedbackAsync(string value, TextBlock label)
    {
        try
        {
            var package = new DataPackage();
            package.SetText(value ?? "");
            Clipboard.SetContent(package);
            Clipboard.Flush();
            label.Text = "已复制";
            await Task.Delay(1500);
            if (label.Text == "已复制") label.Text = "复制";
        }
        catch (Exception ex)
        {
            AppendLogLine("复制失败: " + ex.Message);
        }
    }

    private async void RandomKeyButton_Click(object sender, RoutedEventArgs e)
    {
        if (_store.IsReadOnly) return;
        const string chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
        var bytes = new byte[24];
        System.Security.Cryptography.RandomNumberGenerator.Fill(bytes);
        var key = "sk-deveco-" + new string(bytes.Select(b => chars[b % chars.Length]).ToArray());
        ApiKeyBox.Text = key;
        await SaveSettingsAndRestartAsync();
    }

    private void ProtocolCombo_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_suppressEvents) return;
        var mode = ProtocolCombo.SelectedItem is ComboBoxItem { Tag: string tag } && tag == "openai"
            ? "openai"
            : "anthropic";
        _store.Prefs.ProtocolMode = mode;
        _store.SavePrefs();
        ApplyProtocolTexts();
    }

    private async Task SelectModelAsync(string modelId)
    {
        if (_store.IsReadOnly || _saving) return;
        var id = modelId?.Trim() ?? "";
        if (id.Length == 0) return;
        ModelBox.Text = id;
        await SaveSettingsAndRestartAsync();
    }

    private async void RefreshModelsButton_Click(object sender, RoutedEventArgs e)
    {
        if (!_backend.IsRunning)
        {
            AppendLogLine("请先开启服务后再拉取模型列表");
            return;
        }
        try
        {
            var ids = await _backend.FetchModelsAsync();
            if (ids.Count == 0)
            {
                AppendLogLine("上游未返回可用模型");
                return;
            }
            var flyout = ModelDropDownButton.Flyout as MenuFlyout;
            flyout?.Items.Clear();
            foreach (var id in ids)
            {
                var item = new MenuFlyoutItem { Text = id };
                // 选定即持久化并重启服务生效：以前只改 ModelBox.Text，不点“保存并重启服务”
                // 重启程序后又回到旧模型；运行中的后端也可能用旧 config 快照把 model 写回旧值
                item.Click += async (_, _) =>
                {
                    await SelectModelAsync(id);
                };
                flyout?.Items.Add(item);
            }
            _hasUpstreamModels = true;
            AppendLogLine($"已获取 {ids.Count} 个可用模型: {string.Join(", ", ids)}");
        }
        catch (Exception ex)
        {
            AppendLogLine("拉取模型列表失败: " + ex.Message);
        }
    }

    private void ModelsFlyout_Opening(object sender, object e)
    {
        if (_hasUpstreamModels || sender is not MenuFlyout flyout) return;
        flyout.Items.Clear();
        var current = ModelBox.Text.Trim();
        if (current.Length == 0)
        {
            flyout.Items.Add(new MenuFlyoutItem { Text = "请先输入模型或刷新列表", IsEnabled = false });
            return;
        }
        var item = new MenuFlyoutItem { Text = current };
        item.Click += async (_, _) => await SelectModelAsync(current);
        flyout.Items.Add(item);
    }

    // ------------------------------------------------------------------
    // Account login
    // ------------------------------------------------------------------
    private async void LoginButton_Click(object sender, RoutedEventArgs e)
    {
        if (_loginInProgress || _store.IsReadOnly) return;
        _loginInProgress = true;
        LoginButton.IsEnabled = false;
        LoginButton.Content = "登录中...";
        AppendLogLine("正在启动华为账号 OAuth 登录，请在浏览器中完成授权...");
        try
        {
            var code = await _backend.RunLoginAsync();
            if (code == 0)
            {
                _store.Reload();
                UpdateAccountFromConfig();
                AppendLogLine("华为账号登录成功！");
                if (_backend.IsRunning || _backend.IsStarting)
                {
                    await _backend.StopAsync();
                    await StartServiceAsync();
                }
                else if (_store.Prefs.AutoStart)
                {
                    await StartServiceAsync();
                }
            }
            else
            {
                AppendLogLine($"华为账号登录未完成（退出码 {code}）");
                await ShowMessageAsync("登录未完成", "浏览器授权未完成或已超时，请查看运行日志后重试。");
            }
        }
        catch (Exception ex)
        {
            AppendLogLine("华为账号登录未完成: " + ex.Message);
            if (_store.IsReadOnly) EnterConfigReadOnlyMode();
            await ShowMessageAsync("登录未完成", ex.Message);
        }
        finally
        {
            _loginInProgress = false;
            LoginButton.IsEnabled = !_store.IsReadOnly;
            if (!_store.IsReadOnly) UpdateAccountFromConfig();
        }
    }

    // ------------------------------------------------------------------
    // Logs
    // ------------------------------------------------------------------
    private void AppendLogLine(string line)
    {
        if (string.IsNullOrEmpty(line)) return;
        var cleaned = AnsiRegex.Replace(line, "").Replace("\r", "");
        _log.AppendLine(cleaned);
        if (_log.Length > 300_000)
        {
            _log.Remove(0, _log.Length - 240_000);
        }
        LogText.Text = _log.ToString();
        _ = ScrollLogToEndAsync();
    }

    private async Task ScrollLogToEndAsync()
    {
        await Task.Yield();
        try
        {
            LogScroll.UpdateLayout();
            LogScroll.ChangeView(null, LogScroll.ScrollableHeight, null, true);
        }
        catch { }
    }

    private void ClearLogButton_Click(object sender, RoutedEventArgs e)
    {
        _log.Clear();
        LogText.Text = "";
    }

    private void LogToggleButton_Click(object sender, RoutedEventArgs e)
    {
        var expanding = LogCard.Visibility != Visibility.Visible;
        LogCard.Visibility = expanding ? Visibility.Visible : Visibility.Collapsed;
        LogChevronIcon.Glyph = expanding ? "\uE70D" : "\uE76C";
    }

    private async Task ShowMessageAsync(string title, string message)
    {
        try
        {
            var dialog = new ContentDialog
            {
                Title = title,
                Content = message,
                CloseButtonText = "确定",
                XamlRoot = RootGrid.XamlRoot,
            };
            await dialog.ShowAsync();
        }
        catch
        {
            AppendLogLine($"{title}: {message}");
        }
    }
}

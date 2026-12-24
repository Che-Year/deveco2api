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

        _statusTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2.5) };
        _statusTimer.Tick += StatusTimer_Tick;
        _statusTimer.Start();
        Closed += MainWindow_Closed;

        AppendLogLine($"工作配置: {_store.ConfigPath}");
        if (_store.Prefs.AutoStart)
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
        if (ServiceToggle.IsOn)
            await StartServiceAsync();
        else
            await StopServiceAsync();
    }

    private async Task StartServiceAsync()
    {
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
        if (!int.TryParse(PortBox.Text.Trim(), out var port) || port < 1 || port > 65535)
        {
            await ShowMessageAsync("配置错误", $"端口号无效: {PortBox.Text}");
            return;
        }

        _saving = true;
        SaveButton.IsEnabled = false;
        try
        {
            var c = _store.Config;
            c.Server.Port = port;
            c.Server.ApiKey = ApiKeyBox.Text.Trim();
            c.Deveco.Model = string.IsNullOrWhiteSpace(ModelBox.Text) ? "DeepSeek-V4.1-Flash-1017" : ModelBox.Text.Trim();
            c.Deveco.SessionReuse = SessionReuseCheck.IsChecked == true;
            c.Deveco.AutoMapClaudeModels = AutoMapCheck.IsChecked == true;
            c.Deveco.PassThroughImages = PassThroughImagesCheck.IsChecked == true;
            _store.Prefs.AutoStart = AutoStartCheck.IsChecked == true;
            _store.Prefs.ProtocolMode = ProtocolCombo.SelectedItem is ComboBoxItem { Tag: string tag } && tag == "openai"
                ? "openai"
                : "anthropic";
            _store.SaveConfig();
            _store.SavePrefs();
            ApplyProtocolTexts();
            AppendLogLine($"配置已保存 (model={c.Deveco.Model}, port={port}, session_reuse={c.Deveco.SessionReuse}, pass_through_images={c.Deveco.PassThroughImages})");

            var wasActive = _backend.IsRunning || _backend.IsStarting;
            if (wasActive) await _backend.StopAsync();
            await StartServiceAsync();
        }
        catch (Exception ex)
        {
            AppendLogLine("保存配置失败: " + ex.Message);
            await ShowMessageAsync("保存失败", ex.Message);
        }
        finally
        {
            _saving = false;
            SaveButton.IsEnabled = true;
        }
    }

    private async void AutoStartCheck_Click(object sender, RoutedEventArgs e)
    {
        _store.Prefs.AutoStart = AutoStartCheck.IsChecked == true;
        _store.SavePrefs();
        await Task.CompletedTask;
    }

    private async void LaunchAtLoginCheck_Click(object sender, RoutedEventArgs e)
    {
        var desired = LaunchAtLoginCheck.IsChecked == true;
        var (ok, message) = _store.SetLaunchAtLogin(desired);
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
                item.Click += (_, _) => ModelBox.Text = id;
                flyout?.Items.Add(item);
            }
            ModelDropDownButton.Visibility = Visibility.Visible;
            AppendLogLine($"已获取 {ids.Count} 个可用模型: {string.Join(", ", ids)}");
        }
        catch (Exception ex)
        {
            AppendLogLine("拉取模型列表失败: " + ex.Message);
        }
    }

    // ------------------------------------------------------------------
    // Account login
    // ------------------------------------------------------------------
    private async void LoginButton_Click(object sender, RoutedEventArgs e)
    {
        if (_loginInProgress) return;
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
            await ShowMessageAsync("登录未完成", ex.Message);
        }
        finally
        {
            _loginInProgress = false;
            LoginButton.IsEnabled = true;
            UpdateAccountFromConfig();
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

using DevEco2API.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Windows.UI;

namespace DevEco2API;

[Microsoft.UI.Xaml.Data.Bindable]
public sealed class MonitorRow
{
    internal RequestMetrics Request { get; }
    internal MonitorRow(RequestMetrics request) => Request = request;
    public string Time => DateTime.TryParse(Request.FinishedAt, out var time) ? time.ToString("HH:mm:ss") : "—";
    public string Model => Request.Model;
    public string Protocol => Request.Protocol == "anthropic" ? "Anthropic" : "OpenAI";
    public string State => Request.Status switch { "completed" => "成功", "interrupted" => "中断", _ => "失败" };
    public string First => "首字 " + Seconds(Request.TtftMs);
    public string Elapsed => "总计 " + Seconds(Request.DurationMs);
    public string Speed => Request.TokensPerSecond is double tps ? $"{tps:0.##} t/s" : "—";
    private static string Seconds(double? ms) => ms.HasValue ? $"{ms.Value / 1000:0.###} s" : "—";

    private static string Tokens(long count, bool? estimated) => estimated switch
    {
        true => $"{count:N0}（估算）",
        false => $"{count:N0}",
        null => "—"
    };

    internal string Details => string.Join("\n",
        Model, $"{Request.FinishedAt.Replace('T', ' ')} · {Protocol} · {(Request.Stream ? "流式" : "非流式")}",
        $"状态    {State}", $"输入    {Tokens(Request.Usage.PromptTokens, Request.InputEstimated)}",
        $"输出    {Tokens(Request.Usage.OutputTokens, Request.OutputEstimated)}", First, Elapsed, $"生成速率    {Speed}")
        + (Request.ErrorCategory is string category ? $"\n错误类别    {category}" : "");
}

public sealed partial class MonitorView : UserControl
{
    private BackendService? _backend;
    private CancellationTokenSource? _query;
    private MonitorSnapshot? _snapshot;
    private bool _active;
    private bool _clearing;
    private bool _binding;
    private string[] _modelNames = [];
    private static readonly string[] StatusKeys = ["", "completed", "error", "interrupted"];

    internal event Action? Back;
    public MonitorView() => InitializeComponent();

    internal void SetActive(BackendService backend, bool active)
    {
        if (_active == active) return;
        _backend = backend;
        _active = active;
        if (active) _ = ReloadAsync();
        else CancelQuery();
    }

    private void CancelQuery()
    {
        _query?.Cancel();
        _query = null;
    }

    internal async Task ReloadAsync()
    {
        if (!_active || _query != null || _clearing || _backend == null) return;
        Clear.IsEnabled = _backend.IsRunning;
        if (!_backend.IsRunning)
        {
            Notice.Text = "服务已停止，请返回并启动服务。";
            return;
        }
        using var query = new CancellationTokenSource();
        _query = query;
        Refresh.IsEnabled = false;
        if (_snapshot == null) Notice.Text = "正在加载监控数据…";
        try
        {
            var snapshot = await _backend.FetchMonitorAsync(Range.SelectedIndex == 1 ? 30 : 7, query.Token);
            if (query.IsCancellationRequested) return;
            Notice.Text = string.IsNullOrEmpty(snapshot.StorageError)
                ? $"更新于 {DateTime.Now:HH:mm:ss} · 保留 30 天汇总和最近 1,000 条明细"
                : "历史存储异常，部分数据可能未保存。";
            Render(snapshot);
        }
        catch (OperationCanceledException) when (query.IsCancellationRequested) { }
        catch (Exception)
        {
            if (query.IsCancellationRequested) return;
            Notice.Text = _snapshot == null ? "无法读取监控，请检查服务后重试。" : "刷新失败，当前为上次读取的数据。";
        }
        finally
        {
            if (_query == query) _query = null;
            if (_query == null && !_clearing) Refresh.IsEnabled = true;
        }
    }

    private void Render(MonitorSnapshot snapshot)
    {
        var previous = _snapshot;
        _snapshot = snapshot;
        var day = snapshot.Today;
        Requests.Text = Compact(day.Requests);
        Errors.Text = Compact(day.Errors);
        Input.Text = day.UsageReported > 0 ? Compact(day.TotalInput) : "—";
        Output.Text = day.UsageReported > 0 ? Compact(day.OutputTokens) : "—";
        Hit.Text = day.CacheHitRate is double rate ? $"{rate:0.#%}" : "—";
        Coverage.Text = $"中断 {day.Interrupted} 次 · 今日完整用量 {day.UsageReported}/{day.Requests} 次 · 统计与趋势仅含完整用量";
        if (previous == null || !previous.Trend.SequenceEqual(snapshot.Trend)) DrawTrend(snapshot.Trend);
        if (previous != null && previous.Records.SequenceEqual(snapshot.Records)) return;

        var modelNames = snapshot.Records.Select(r => r.Model).Where(m => m.Length > 0).Distinct().Order().ToArray();
        if (Models.ItemsSource == null || !_modelNames.SequenceEqual(modelNames))
        {
            var old = Models.SelectedIndex > 0 ? Models.SelectedItem as string : null;
            _binding = true;
            _modelNames = modelNames;
            Models.ItemsSource = new[] { "全部模型" }.Concat(modelNames).ToList();
            Models.SelectedIndex = Array.IndexOf(modelNames, old) + 1;
            _binding = false;
        }
        Filter();
    }

    private static string Compact(long value) => value switch
    {
        >= 1_000_000_000 => $"{value / 1e9:0.#}B",
        >= 1_000_000 => $"{value / 1e6:0.#}M",
        >= 10_000 => $"{value / 1e3:0.#}K",
        _ => value.ToString("N0")
    };

    private void DrawTrend(List<DayMetrics> days)
    {
        Bars.Children.Clear();
        Bars.ColumnDefinitions.Clear();
        StartDay.Text = days.FirstOrDefault()?.Date ?? "";
        EndDay.Text = days.LastOrDefault()?.Date ?? "";
        var peak = Math.Max(1, days.Select(d => (double)d.TotalInput + d.OutputTokens).DefaultIfEmpty().Max());
        var blue = new SolidColorBrush(Color.FromArgb(255, 0, 93, 180));
        var green = new SolidColorBrush(Color.FromArgb(255, 8, 119, 87));
        foreach (var day in days)
        {
            var column = new StackPanel { VerticalAlignment = VerticalAlignment.Bottom, Background = new SolidColorBrush(Microsoft.UI.Colors.Transparent) };
            var name = day.UsageReported == 0 ? $"{day.Date} · 无完整用量" :
                $"{day.Date} · 输入 {day.TotalInput:N0} · 输出 {day.OutputTokens:N0}";
            AutomationProperties.SetName(column, name);
            ToolTipService.SetToolTip(column, name);
            Grid.SetColumn(column, Bars.ColumnDefinitions.Count);
            Bars.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            column.Children.Add(new Border { Height = 90 * (day.OutputTokens / peak), Background = green });
            column.Children.Add(new Border { Height = 90 * (day.TotalInput / peak), Background = blue });
            column.Children.Add(new Border { Height = 2, Background = blue, Opacity = 0.15 });
            Bars.Children.Add(column);
        }
    }

    private void Filter()
    {
        if (_binding || _snapshot == null) return;
        var status = StatusKeys[Math.Max(0, Status.SelectedIndex)];
        var model = Models.SelectedIndex > 0 ? Models.SelectedItem as string : null;
        var rows = _snapshot.Records
            .Where(item => (status == "" || item.Status == status) && (model == null || item.Model == model))
            .Select(item => new MonitorRow(item)).ToList();
        History.ItemsSource = rows;
        CountLabel.Text = rows.Count == 0 ? "暂无匹配的请求" : $"{rows.Count} 条请求 · 按结束时间倒序 · 选择一行查看详情";
    }

    private void Back_Click(object sender, RoutedEventArgs e) => Back?.Invoke();
    private async void Refresh_Click(object sender, RoutedEventArgs e) => await ReloadAsync();
    private void Filter_SelectionChanged(object sender, SelectionChangedEventArgs e) => Filter();

    private async void Range_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        CancelQuery();
        await ReloadAsync();
    }

    private async void History_ItemClick(object sender, ItemClickEventArgs e)
    {
        if (e.ClickedItem is not MonitorRow row) return;
        var dialog = new ContentDialog
        {
            XamlRoot = XamlRoot, Title = "请求详情", CloseButtonText = "关闭",
            Content = new TextBlock { Text = row.Details, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true }
        };
        await dialog.ShowAsync();
    }

    private async void Clear_Click(object sender, RoutedEventArgs e)
    {
        if (_backend == null || _clearing) return;
        var dialog = new ContentDialog
        {
            XamlRoot = XamlRoot, Title = "清空监控记录？",
            Content = "将删除全部每日汇总和请求明细，此操作无法撤销。",
            PrimaryButtonText = "清空", CloseButtonText = "取消"
        };
        if (await dialog.ShowAsync() != ContentDialogResult.Primary || !_active) return;
        CancelQuery();
        _clearing = true;
        Clear.IsEnabled = Refresh.IsEnabled = false;
        using var clear = new CancellationTokenSource();
        _query = clear;
        try
        {
            await _backend.ClearMonitorAsync(clear.Token);
            _snapshot = null;
            History.ItemsSource = null;
            Models.ItemsSource = null;
            Status.SelectedIndex = 0;
            Requests.Text = Errors.Text = Input.Text = Output.Text = Hit.Text = "—";
            CountLabel.Text = Coverage.Text = "";
            DrawTrend([]);
        }
        catch (Exception)
        {
            Notice.Text = "清空未完成，请检查服务与存储后重试。";
            return;
        }
        finally
        {
            _query = null;
            _clearing = false;
            Clear.IsEnabled = Refresh.IsEnabled = true;
        }
        await ReloadAsync();
    }
}

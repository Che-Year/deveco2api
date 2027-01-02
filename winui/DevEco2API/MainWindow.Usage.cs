using DevEco2API.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Windows.UI;

namespace DevEco2API;

public sealed partial class MainWindow
{
    private bool _pollingStatus;

    private async void StatusTimer_Tick(object? sender, object e)
    {
        if (MonitorHost.Visibility == Visibility.Visible)
        {
            await _monitor.ReloadAsync();
            return;
        }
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
}

using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace DevEco2API;

public sealed partial class MainWindow
{
    private bool _hasUpstreamModels;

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
            _editor.SetSyncMessage("请先开启服务");
            return;
        }
        RefreshModelsButton.IsEnabled = false;
        _editor.SetSyncMessage("正在获取上游模型…");
        var config = _store.Config;
        try
        {
            var models = await _backend.FetchModelsAsync(_lifetime.Token);
            if (_lifetime.IsCancellationRequested) return;
            if (_store.Config != config || !_backend.IsRunning)
            {
                _editor.SetSyncMessage("服务已变更，请重新刷新模型");
                return;
            }
            if (models.Count == 0)
            {
                _editor.SetSyncMessage("上游未返回可用模型");
                AppendLogLine("上游未返回可用模型");
                return;
            }
            _editor.UpdateModels(models);
            var flyout = ModelDropDownButton.Flyout as MenuFlyout;
            flyout?.Items.Clear();
            foreach (var model in models)
            {
                var id = model.Id;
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
            AppendLogLine($"已获取 {models.Count} 个可用模型");
        }
        catch (Exception ex)
        {
            if (_lifetime.IsCancellationRequested) return;
            _editor.SetSyncMessage("刷新失败，请重试");
            AppendLogLine("拉取模型列表失败: " + ex.Message);
        }
        finally
        {
            if (!_lifetime.IsCancellationRequested) RefreshModelsButton.IsEnabled = true;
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
}

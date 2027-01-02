using DevEco2API.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;

namespace DevEco2API;

public sealed partial class ModelEditor : UserControl
{
    private readonly List<(TextBox Name, TextBox Target)> _rows = new();
    private Dictionary<string, string> _original = new();
    private List<ModelInfo> _models = new();
    private DateTime? _lastSync;
    private ConfigStore _store = null!;
    private TextBox _model = null!;
    private CheckBox _autoMap = null!;
    private CheckBox _images = null!;

    public ModelEditor() => InitializeComponent();

    internal void Connect(ConfigStore store, TextBox model, CheckBox autoMap, CheckBox images)
    {
        _store = store;
        _model = model;
        _autoMap = autoMap;
        _images = images;
        model.TextChanged += (_, _) =>
        {
            Inspector.SelectedItem = _models.FirstOrDefault(info => info.Id == model.Text.Trim())?.Id;
            UpdatePreview();
            ShowCapabilities();
        };
        autoMap.Click += (_, _) => UpdatePreview();
        images.Click += (_, _) => ShowCapabilities();
        SyncStatus.Text = "刷新上游模型后可查看模型能力。";
        LoadAliases();
    }

    internal void LoadAliases(Dictionary<string, string>? reloaded = null)
    {
        _original = new(reloaded ?? _store.Config.Deveco.ModelAliases);
        Rows.Children.Clear();
        _rows.Clear();
        foreach (var entry in _original) AddRow(entry.Key, entry.Value);
        UpdatePreview();
        ShowCapabilities();
    }

    private async void Reload_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new ContentDialog
        {
            XamlRoot = XamlRoot, Title = "重新加载别名？", Content = "尚未保存的别名改动将丢失。",
            PrimaryButtonText = "重新加载", CloseButtonText = "取消"
        };
        if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
        try
        {
            LoadAliases(_store.ReadAliases());
        }
        catch (Exception)
        {
            ShowError("读取别名失败，请检查配置文件。");
        }
    }

    private void Add_Click(object sender, RoutedEventArgs e)
    {
        AddRow("", "");
        UpdatePreview();
        _rows[^1].Name.Focus(FocusState.Programmatic);
    }

    private void AddRow(string alias, string target)
    {
        var row = new Grid { ColumnSpacing = 6 };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        var nameBox = new TextBox { Text = alias, PlaceholderText = "别名" };
        var targetBox = new TextBox { Text = target, PlaceholderText = "目标模型" };
        AutomationProperties.SetName(nameBox, "别名");
        AutomationProperties.SetName(targetBox, "目标模型");
        var remove = new Button { Content = "删除" };
        Grid.SetColumn(targetBox, 1);
        Grid.SetColumn(remove, 2);
        row.Children.Add(nameBox);
        row.Children.Add(targetBox);
        row.Children.Add(remove);
        Rows.Children.Add(row);
        _rows.Add((nameBox, targetBox));
        nameBox.TextChanged += (_, _) => UpdatePreview();
        targetBox.TextChanged += (_, _) => UpdatePreview();
        remove.Click += (_, _) =>
        {
            _rows.Remove((nameBox, targetBox));
            Rows.Children.Remove(row);
            UpdatePreview();
        };
    }

    private void ShowError(string message)
    {
        Validation.Text = message;
        Validation.Visibility = Visibility.Visible;
        Details.IsExpanded = true;
        Resolved.Text = "";
    }

    private void PreviewName_TextChanged(object sender, TextChangedEventArgs e) => UpdatePreview();

    private AliasDraft? UpdatePreview()
    {
        if (_model == null) return null;
        try
        {
            var aliases = ModelAliases.Validate(_rows.Select(row => (row.Name.Text, row.Target.Text)));
            var result = ModelAliases.Resolve(PreviewName.Text, aliases, _model.Text, _autoMap.IsChecked == true);
            Resolved.Text = $"最终模型  →  {result}";
            Validation.Visibility = Visibility.Collapsed;
            return new AliasDraft(_original, aliases);
        }
        catch (ArgumentException ex)
        {
            ShowError(ex.Message);
            return null;
        }
    }

    internal AliasDraft? GetDraft() => UpdatePreview();

    internal void SetSyncMessage(string text)
    {
        SyncStatus.Text = _lastSync is DateTime last ? $"{text} · 上次同步 {last:MM-dd HH:mm:ss}" : text;
    }

    internal void UpdateModels(List<ModelInfo> models)
    {
        _models = models;
        _lastSync = DateTime.Now;
        SetSyncMessage($"已获取 {models.Count} 个模型");
        Inspector.ItemsSource = models.Select(item => item.Id).ToList();
        Inspector.SelectedItem = models.FirstOrDefault(item => item.Id == _model.Text.Trim())?.Id;
        ShowCapabilities();
    }

    private void Inspector_SelectionChanged(object sender, SelectionChangedEventArgs e) => ShowCapabilities();

    private void ShowCapabilities()
    {
        if (_model == null) return;
        var id = Inspector.SelectedItem as string ?? _model.Text.Trim();
        var info = _models.Find(model => model.Id == id);
        static string Source(string? value, string fallback = "未提供")
            => string.IsNullOrWhiteSpace(value) ? fallback : value + "（上游）";
        var image = _images.IsChecked == true || _store.Config.Deveco.VisionModels.Contains(id)
            ? "允许透传（本地配置）" : "未提供";
        var thinking = _store.Config.Deveco.ThinkingModels.Contains(id)
            ? "解析思考内容（本地配置）" : "未提供";
        Capabilities.Text = string.Join("\n",
            $"上下文    {Source(info?.Context)}", $"输出上限    {Source(info?.MaxOutput)}",
            $"图片    {Source(info?.Image, image)}", $"工具    {Source(info?.Tools)}",
            $"思考    {Source(info?.Thinking, thinking)}");
    }
}

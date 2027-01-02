using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using Microsoft.Win32;
using Tomlyn;
using Tomlyn.Parsing;
using Tomlyn.Serialization;

namespace DevEco2API.Services;

/// <summary>配置默认值。上游 2026-12 起默认模型为 DeepSeek-V4.1-Flash-1214，旧的 1017 已不在上游模型列表里。</summary>
public static class ConfigDefaults
{
    public const string DefaultModel = "DeepSeek-V4.1-Flash-1214";
    public const string LegacyDefaultModel = "DeepSeek-V4.1-Flash-1017";

    /// <summary>旧默认模型 1017 已下线，读取时按新默认迁移，避免配置停在不可用模型上。</summary>
    public static string MigrateModel(string? model) =>
        string.IsNullOrWhiteSpace(model) || model == LegacyDefaultModel ? DefaultModel : model;
}

public sealed class ServerConfigModel
{
    [TomlPropertyName("host")] public string Host { get; set; } = "127.0.0.1";
    [TomlPropertyName("port")] public int Port { get; set; } = 10102;
    [TomlPropertyName("api_key")] public string ApiKey { get; set; } = "sk-deveco2api";
}

public sealed class AuthConfigModel
{
    [TomlPropertyName("jwt_token")] public string JwtToken { get; set; } = "";
    [TomlPropertyName("access_token")] public string AccessToken { get; set; } = "";
    [TomlPropertyName("refresh_token")] public string RefreshToken { get; set; } = "";
    [TomlPropertyName("user_id")] public string UserId { get; set; } = "";
    [TomlPropertyName("user_name")] public string UserName { get; set; } = "";
}

public sealed class DevecoConfigModel
{
    [TomlPropertyName("base_url")] public string BaseUrl { get; set; } = "https://cn.devecostudio.huawei.com";
    [TomlPropertyName("auth_url")] public string AuthUrl { get; set; } = "console/DevEcoIDE/apply";
    [TomlPropertyName("temp_token_check_url")] public string TempTokenCheckUrl { get; set; } = "authrouter/auth/api/temptoken/check";
    [TomlPropertyName("jwt_token_check_url")] public string JwtTokenCheckUrl { get; set; } = "authrouter/auth/api/jwToken/check";
    [TomlPropertyName("app_id")] public string AppId { get; set; } = "1008";
    [TomlPropertyName("callback_port")] public int CallbackPort { get; set; } = 10101;
    [TomlPropertyName("model")] public string Model { get; set; } = ConfigDefaults.DefaultModel;
    [TomlPropertyName("client")] public string Client { get; set; } = "cli";
    [TomlPropertyName("project")] public string Project { get; set; } = "global";
    [TomlPropertyName("user_agent")] public string UserAgent { get; set; } = "deveco/0.2.0";
    [TomlPropertyName("keepalive_hours")] public double KeepaliveHours { get; set; } = 6.0;
    [TomlPropertyName("thinking_models")] public List<string> ThinkingModels { get; set; } = new() { ConfigDefaults.DefaultModel, "GLM-5.3" };
    [TomlPropertyName("session_reuse")] public bool SessionReuse { get; set; } = true;
    [TomlPropertyName("session_ttl_minutes")] public int SessionTtlMinutes { get; set; } = 30;
    [TomlPropertyName("auto_map_claude_models")] public bool AutoMapClaudeModels { get; set; } = true;
    [TomlPropertyName("model_aliases")] public Dictionary<string, string> ModelAliases { get; set; } = new();
    [TomlPropertyName("pass_through_images")] public bool PassThroughImages { get; set; } = false;
    [TomlPropertyName("vision_models")] public List<string> VisionModels { get; set; } = new() { "Qwen3_VL_235B_A22B_Instruct", "Qwen3_5_397B_A17B_w8a8_single" };
    [TomlPropertyName("auth")] public AuthConfigModel Auth { get; set; } = new();
}

public sealed class LoggingConfigModel
{
    [TomlPropertyName("level")] public string Level { get; set; } = "INFO";
}

public sealed class AppConfigModel
{
    [TomlPropertyName("server")] public ServerConfigModel Server { get; set; } = new();
    [TomlPropertyName("deveco")] public DevecoConfigModel Deveco { get; set; } = new();
    [TomlPropertyName("logging")] public LoggingConfigModel Logging { get; set; } = new();
}

public sealed class UiPrefs
{
    [JsonPropertyName("auto_start")] public bool AutoStart { get; set; } = true;
    [JsonPropertyName("protocol_mode")] public string ProtocolMode { get; set; } = "anthropic";
}

/// <summary>The exact set of config.toml fields owned by the UI.</summary>
public sealed record UiEditableSettings(
    int Port,
    string ApiKey,
    string Model,
    bool SessionReuse,
    bool AutoMapClaudeModels,
    bool PassThroughImages)
{
    internal static UiEditableSettings From(AppConfigModel config) =>
        new(config.Server.Port, config.Server.ApiKey, config.Deveco.Model, config.Deveco.SessionReuse,
            config.Deveco.AutoMapClaudeModels, config.Deveco.PassThroughImages);

    internal UiEditableSettings Merge(UiEditableSettings original, AppConfigModel latest) =>
        new(Port == original.Port ? latest.Server.Port : Port,
            ApiKey == original.ApiKey ? latest.Server.ApiKey : ApiKey,
            Model == original.Model ? latest.Deveco.Model : Model,
            SessionReuse == original.SessionReuse ? latest.Deveco.SessionReuse : SessionReuse,
            AutoMapClaudeModels == original.AutoMapClaudeModels ? latest.Deveco.AutoMapClaudeModels : AutoMapClaudeModels,
            PassThroughImages == original.PassThroughImages ? latest.Deveco.PassThroughImages : PassThroughImages);
}

/// <summary>
/// Owns %APPDATA%\DevEco2API\{config.toml,ui_prefs.json} and the startup registry entry.
/// SaveUiSettings patches only the UI-owned keys in the latest on-disk TOML text: [deveco.auth]
/// (tokens written by the Python backend / login subprocess), unedited aliases, thinking_models,
/// vision_models and every other untouched section are preserved byte-for-byte.
/// </summary>
public sealed class ConfigStore
{
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private readonly string _runValueName;

    public string ConfigDirectory { get; }
    public string ConfigPath { get; }
    public string PrefsPath { get; }
    public AppConfigModel Config { get; private set; } = new();
    public UiPrefs Prefs { get; private set; } = new();
    public string? LoadError { get; private set; }
    public bool IsReadOnly => LoadError != null;
    private readonly JsonSerializerOptions _jsonOptions = new() { WriteIndented = true };

    public ConfigStore()
    {
        var overrideDir = Environment.GetEnvironmentVariable("DEVECO2API_CONFIG_DIR");
        ConfigDirectory = !string.IsNullOrWhiteSpace(overrideDir)
            ? overrideDir
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "DevEco2API");
        ConfigPath = Path.Combine(ConfigDirectory, "config.toml");
        PrefsPath = Path.Combine(ConfigDirectory, "ui_prefs.json");
        var overrideRunValue = Environment.GetEnvironmentVariable("DEVECO2API_RUN_VALUE_NAME");
        _runValueName = string.IsNullOrWhiteSpace(overrideRunValue) ? "DevEco2API" : overrideRunValue.Trim();
    }

    public void LoadOrCreate()
    {
        LoadPrefs();
        try
        {
            if (!File.Exists(ConfigPath))
            {
                Config = new AppConfigModel();
                WriteConfigText(TomlSerializer.Serialize(Config));
            }
            else
            {
                Config = ReadConfigFromDisk();
            }
            LoadError = null;
        }
        catch (Exception ex)
        {
            LoadError = ex.Message;
            Config = new AppConfigModel();
            throw new InvalidOperationException("读取配置文件失败: " + ex.Message, ex);
        }
    }

    public void Reload()
    {
        try
        {
            Config = ReadConfigFromDisk();
            LoadError = null;
        }
        catch (Exception ex)
        {
            LoadError = ex.Message;
            Config = new AppConfigModel();
            throw new InvalidOperationException("读取配置文件失败: " + ex.Message, ex);
        }
    }

    private static AppConfigModel ParseAndNormalize(string text)
    {
        var model = TomlSerializer.Deserialize<AppConfigModel>(text) ?? new AppConfigModel();
        model.Server ??= new ServerConfigModel();
        model.Deveco ??= new DevecoConfigModel();
        model.Logging ??= new LoggingConfigModel();
        model.Deveco.Auth ??= new AuthConfigModel();
        model.Deveco.ModelAliases ??= new Dictionary<string, string>();
        model.Deveco.ThinkingModels ??= new List<string>();
        model.Deveco.VisionModels ??= new List<string>();
        if (string.IsNullOrWhiteSpace(model.Server.Host)) model.Server.Host = "127.0.0.1";
        if (model.Server.Port <= 0) model.Server.Port = 10102;
        if (string.IsNullOrWhiteSpace(model.Server.ApiKey)) model.Server.ApiKey = "sk-deveco2api";
        model.Deveco.Model = ConfigDefaults.MigrateModel(model.Deveco.Model);
        if (model.Deveco.ThinkingModels.Count > 0)
        {
            var migrated = model.Deveco.ThinkingModels
                .Select(m => m == ConfigDefaults.LegacyDefaultModel ? ConfigDefaults.DefaultModel : m)
                .Distinct()
                .ToList();
            model.Deveco.ThinkingModels = migrated;
        }
        return model;
    }

    internal Dictionary<string, string> ReadAliases() => ReadConfigFromDisk().Deveco.ModelAliases;

    private AppConfigModel ReadConfigFromDisk()
    {
        var text = File.ReadAllText(ConfigPath, Encoding.UTF8);
        return ParseAndNormalize(text);
    }

    private void WriteConfigText(string text)
    {
        Directory.CreateDirectory(ConfigDirectory);
        if (!text.EndsWith('\n')) text += "\n";
        // Atomic replace: never truncate an existing config.toml in place.
        var tempPath = ConfigPath + ".tmp-" + Guid.NewGuid().ToString("N");
        File.WriteAllText(tempPath, text, new UTF8Encoding(false));
        try
        {
            File.Move(tempPath, ConfigPath, overwrite: true);
        }
        catch
        {
            try { File.Delete(tempPath); } catch { }
            throw;
        }
    }

    /// <summary>
    /// Saves editable settings and optional alias changes. Re-reads the latest config.toml from disk and
    /// patches those keys in the raw TOML text so tokens / aliases / model lists are never
    /// overwritten by a stale in-memory snapshot. Refuses to save if the file is missing or
    /// cannot be parsed (the original file is left untouched).
    /// </summary>
    public AppConfigModel SaveUiSettings(UiEditableSettings settings, AliasDraft? aliases = null,
        UiEditableSettings? original = null)
    {
        if (IsReadOnly)
            throw new InvalidOperationException("配置文件读取失败，当前为只读模式，已取消保存以保护原文件。");
        if (!File.Exists(ConfigPath))
        {
            LoadError = "配置文件不存在";
            throw new InvalidOperationException("配置文件不存在，已取消保存以保护现有设置。请重新启动 DevEco2API。");
        }

        using var configLock = new FileStream(ConfigPath + ".lock", FileMode.OpenOrCreate,
            FileAccess.ReadWrite, FileShare.ReadWrite);
        for (var attempt = 0; ; attempt++)
        {
            try
            {
                configLock.Lock(0, 1);
                break;
            }
            catch (IOException) when (attempt < 20)
            {
                Thread.Sleep(25);
            }
        }
        string raw;
        AppConfigModel latest;
        try
        {
            raw = File.ReadAllText(ConfigPath, Encoding.UTF8);
            latest = ParseAndNormalize(raw);
        }
        catch (Exception ex)
        {
            LoadError = ex.Message;
            throw new InvalidOperationException("现有配置文件无法解析，已取消保存以保护原文件: " + ex.Message, ex);
        }

        // 旧默认模型 1017 已下线：用户手选的旧值也按新默认保存，避免写回一个不可用模型
        if (original != null) settings = settings.Merge(original, latest);
        var effective = settings with { Model = ConfigDefaults.MigrateModel(settings.Model) };
        var mergedAliases = aliases is { Changed: true } ? aliases.Merge(latest.Deveco.ModelAliases) : null;
        string patched;
        AppConfigModel parsed;
        try
        {
            patched = ConfigTextPatcher.Apply(raw, effective, mergedAliases);
            parsed = ParseAndNormalize(patched);
        }
        catch (Exception ex)
        {
            LoadError = ex.Message;
            throw new InvalidOperationException("生成新配置失败，已取消保存以保护原文件: " + ex.Message, ex);
        }

        if (parsed.Server.Port != effective.Port ||
            !ModelAliases.Equal(parsed.Deveco.ModelAliases, mergedAliases ?? latest.Deveco.ModelAliases) ||
            parsed.Server.ApiKey != effective.ApiKey ||
            parsed.Deveco.Model != effective.Model ||
            parsed.Deveco.SessionReuse != effective.SessionReuse ||
            parsed.Deveco.AutoMapClaudeModels != effective.AutoMapClaudeModels ||
            parsed.Deveco.PassThroughImages != effective.PassThroughImages)
        {
            throw new InvalidOperationException("写回校验失败：配置内容与界面设置不一致，已取消保存。");
        }

        WriteConfigText(patched);
        Config = parsed;
        LoadError = null;
        return Config;
    }

    public void LoadPrefs()
    {
        try
        {
            if (File.Exists(PrefsPath))
            {
                var prefs = JsonSerializer.Deserialize<UiPrefs>(File.ReadAllText(PrefsPath, Encoding.UTF8));
                if (prefs != null) Prefs = prefs;
            }
        }
        catch
        {
            // Corrupt prefs should never prevent the app from starting.
        }
        if (Prefs.ProtocolMode != "openai" && Prefs.ProtocolMode != "anthropic")
            Prefs.ProtocolMode = "anthropic";
    }

    public void SavePrefs()
    {
        try
        {
            Directory.CreateDirectory(ConfigDirectory);
            File.WriteAllText(PrefsPath, JsonSerializer.Serialize(Prefs, _jsonOptions) + "\n", new UTF8Encoding(false));
        }
        catch
        {
            // Preferences are best-effort; config.toml is the source of truth.
        }
    }

    public string BaseUrl => $"http://{Config.Server.Host}:{Config.Server.Port}";

    public string? GetLaunchAtLoginCommand()
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKeyPath, false);
            return key?.GetValue(_runValueName) as string;
        }
        catch
        {
            return null;
        }
    }

    public bool IsLaunchAtLoginEnabled()
        => !string.IsNullOrWhiteSpace(GetLaunchAtLoginCommand());

    /// <summary>
    /// Registers the actual UI executable path (explicitly supplied by the caller), quoted so
    /// paths with spaces or CJK characters work. Does not rely on Environment.ProcessPath,
    /// which may point at a bootstrapper/launcher in some deployments.
    /// </summary>
    public (bool ok, string message) SetLaunchAtLogin(bool enabled, string uiExecutablePath)
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKeyPath, true)
                            ?? Registry.CurrentUser.CreateSubKey(RunKeyPath);
            if (!enabled)
            {
                key.DeleteValue(_runValueName, false);
                return (true, "已关闭开机自启");
            }
            if (string.IsNullOrWhiteSpace(uiExecutablePath) || !File.Exists(uiExecutablePath))
                return (false, "无法确定当前界面主程序的路径（文件不存在）");
            var fullPath = Path.GetFullPath(uiExecutablePath);
            var command = $"\"{fullPath}\"";
            key.SetValue(_runValueName, command, RegistryValueKind.String);
            return (true, $"已开启开机自启: {command}");
        }
        catch (Exception ex)
        {
            return (false, $"操作注册表失败: {ex.Message}");
        }
    }

    /// <summary>If autostart is already enabled, keep the registry path in sync with the current UI executable.</summary>
    public bool RefreshLaunchAtLoginPathIfEnabled(string uiExecutablePath)
    {
        var current = GetLaunchAtLoginCommand();
        if (string.IsNullOrWhiteSpace(current)) return false;
        if (string.IsNullOrWhiteSpace(uiExecutablePath) || !File.Exists(uiExecutablePath)) return false;
        var expected = $"\"{Path.GetFullPath(uiExecutablePath)}\"";
        if (string.Equals(current, expected, StringComparison.OrdinalIgnoreCase)) return false;
        var (ok, _) = SetLaunchAtLogin(true, uiExecutablePath);
        return ok;
    }
}

/// <summary>
/// Minimal line-based TOML patcher for the UI-owned keys. It never serializes the typed model
/// back over the file; untouched sections (especially [deveco.auth]) stay byte-for-byte intact.
/// </summary>
internal static class ConfigTextPatcher
{
    private static readonly Regex HeaderRegex = new(@"^\s*\[", RegexOptions.Compiled);

    public static string Apply(string text, UiEditableSettings settings, Dictionary<string, string>? aliases = null)
    {
        var newline = text.Contains("\r\n", StringComparison.Ordinal) ? "\r\n" : "\n";
        var trailingNewline = text.EndsWith('\n');
        var normalized = text.Replace("\r\n", "\n");
        var lines = normalized.Split('\n').ToList();
        if (trailingNewline && lines.Count > 0 && lines[^1].Length == 0)
            lines.RemoveAt(lines.Count - 1);

        var sections = new (string Section, (string Key, string Value)[] Values)[]
        {
            ("server", new[]
            {
                ("port", settings.Port.ToString(CultureInfo.InvariantCulture)),
                ("api_key", Quote(settings.ApiKey)),
            }),
            ("deveco", new[]
            {
                ("model", Quote(settings.Model)),
                ("session_reuse", Bool(settings.SessionReuse)),
                ("auto_map_claude_models", Bool(settings.AutoMapClaudeModels)),
                ("pass_through_images", Bool(settings.PassThroughImages)),
            }),
        };

        foreach (var (section, values) in sections)
            SetSectionValues(lines, section, values);

        var result = string.Join(newline, lines);
        if (trailingNewline || result.Length > 0) result += newline;
        if (aliases == null) return result;

        // The backend and old UI versions wrote either a table or an inline dictionary.
        // Remove just that TOML node, preserving unrelated settings, comments and auth.
        var doc = SyntaxParser.Parse(result);
        if (doc.HasErrors) throw new InvalidOperationException("无法解析现有别名配置。");
        foreach (var table in doc.Tables.ToArray())
        {
            var name = table.Name?.ToString().Trim();
            if (name == "deveco.model_aliases")
                doc.Tables.RemoveChild(table);
            else if (name == "deveco")
            {
                foreach (var item in table.Items.ToArray())
                    if (item.Key?.ToString().Trim() == "model_aliases")
                        table.Items.RemoveChild(item);
            }
        }
        var builder = new StringBuilder(doc.ToString());
        if (builder.Length > 0 && builder[^1] != '\n') builder.Append(newline);
        builder.Append("[deveco.model_aliases]").Append(newline);
        foreach (var (key, target) in aliases)
            builder.Append(Quote(key)).Append(" = ").Append(Quote(target)).Append(newline);
        return builder.ToString();
    }

    private static void SetSectionValues(List<string> lines, string section, (string Key, string Value)[] values)
    {
        var headerPattern = new Regex(@"^\s*\[\s*" + Regex.Escape(section) + @"\s*\]\s*(?:#.*)?$", RegexOptions.Compiled);
        var start = -1;
        for (var i = 0; i < lines.Count; i++)
        {
            if (headerPattern.IsMatch(lines[i]))
            {
                start = i;
                break;
            }
        }
        if (start < 0)
        {
            if (lines.Count > 0 && lines[^1].Length > 0) lines.Add("");
            lines.Add($"[{section}]");
            foreach (var (key, value) in values) lines.Add($"{key} = {value}");
            return;
        }

        var end = lines.Count;
        for (var i = start + 1; i < lines.Count; i++)
        {
            if (HeaderRegex.IsMatch(lines[i]))
            {
                end = i;
                break;
            }
        }

        foreach (var (key, value) in values)
        {
            var keyPattern = new Regex(@"^(\s*)" + Regex.Escape(key) + @"\s*=", RegexOptions.Compiled);
            var found = false;
            for (var i = start + 1; i < end; i++)
            {
                var match = keyPattern.Match(lines[i]);
                if (!match.Success) continue;
                lines[i] = $"{match.Groups[1].Value}{key} = {value}";
                found = true;
                break;
            }
            if (found) continue;
            // Insert before trailing blank lines/comments at the end of the section.
            var insertAt = end;
            while (insertAt > start + 1 && (lines[insertAt - 1].Trim().Length == 0 || lines[insertAt - 1].TrimStart().StartsWith('#')))
                insertAt--;
            lines.Insert(insertAt, $"{key} = {value}");
            end++;
        }
    }

    private static string Bool(bool value) => value ? "true" : "false";

    private static string Quote(string value)
    {
        var sb = new StringBuilder(value.Length + 2);
        sb.Append('"');
        foreach (var c in value)
        {
            switch (c)
            {
                case '\\': sb.Append("\\\\"); break;
                case '"': sb.Append("\\\""); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20 || c == 0x7F) sb.Append("\\u").Append(((int)c).ToString("X4", CultureInfo.InvariantCulture));
                    else sb.Append(c);
                    break;
            }
        }
        sb.Append('"');
        return sb.ToString();
    }
}

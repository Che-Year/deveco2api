using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Win32;
using Tomlyn;
using Tomlyn.Serialization;

namespace DevEco2API.Services;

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
    [TomlPropertyName("model")] public string Model { get; set; } = "DeepSeek-V4.1-Flash-1017";
    [TomlPropertyName("client")] public string Client { get; set; } = "cli";
    [TomlPropertyName("project")] public string Project { get; set; } = "global";
    [TomlPropertyName("user_agent")] public string UserAgent { get; set; } = "deveco/0.2.0";
    [TomlPropertyName("keepalive_hours")] public double KeepaliveHours { get; set; } = 6.0;
    [TomlPropertyName("thinking_models")] public List<string> ThinkingModels { get; set; } = new() { "DeepSeek-V4.1-Flash-1017", "GLM-5.3" };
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

/// <summary>
/// Owns %APPDATA%\DevEco2API\{config.toml,ui_prefs.json} and the startup registry entry,
/// using the exact same on-disk format as the Python backend / previous Tkinter GUI.
/// </summary>
public sealed class ConfigStore
{
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunValueName = "DevEco2API";

    public string ConfigDirectory { get; }
    public string ConfigPath { get; }
    public string PrefsPath { get; }
    public AppConfigModel Config { get; private set; } = new();
    public UiPrefs Prefs { get; private set; } = new();
    private readonly JsonSerializerOptions _jsonOptions = new() { WriteIndented = true };

    public ConfigStore()
    {
        var overrideDir = Environment.GetEnvironmentVariable("DEVECO2API_CONFIG_DIR");
        ConfigDirectory = !string.IsNullOrWhiteSpace(overrideDir)
            ? overrideDir
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "DevEco2API");
        ConfigPath = Path.Combine(ConfigDirectory, "config.toml");
        PrefsPath = Path.Combine(ConfigDirectory, "ui_prefs.json");
    }

    public void LoadOrCreate()
    {
        Directory.CreateDirectory(ConfigDirectory);
        if (!File.Exists(ConfigPath))
        {
            Config = new AppConfigModel();
            SaveConfig();
        }
        else
        {
            Reload();
        }
        LoadPrefs();
    }

    public void Reload()
    {
        var text = File.ReadAllText(ConfigPath, Encoding.UTF8);
        Config = TomlSerializer.Deserialize<AppConfigModel>(text) ?? new AppConfigModel();
        Config.Server ??= new ServerConfigModel();
        Config.Deveco ??= new DevecoConfigModel();
        Config.Logging ??= new LoggingConfigModel();
        Config.Deveco.Auth ??= new AuthConfigModel();
        Config.Deveco.ModelAliases ??= new Dictionary<string, string>();
        Config.Deveco.ThinkingModels ??= new List<string>();
        Config.Deveco.VisionModels ??= new List<string>();
        if (string.IsNullOrWhiteSpace(Config.Server.Host)) Config.Server.Host = "127.0.0.1";
        if (Config.Server.Port <= 0) Config.Server.Port = 10102;
        if (string.IsNullOrWhiteSpace(Config.Server.ApiKey)) Config.Server.ApiKey = "sk-deveco2api";
        if (string.IsNullOrWhiteSpace(Config.Deveco.Model)) Config.Deveco.Model = "DeepSeek-V4.1-Flash-1017";
    }

    public void SaveConfig()
    {
        Directory.CreateDirectory(ConfigDirectory);
        var text = TomlSerializer.Serialize(Config);
        if (!text.EndsWith('\n')) text += "\n";
        File.WriteAllText(ConfigPath, text, new UTF8Encoding(false));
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

    public bool IsLaunchAtLoginEnabled()
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKeyPath, false);
            return key?.GetValue(RunValueName) != null;
        }
        catch
        {
            return false;
        }
    }

    public (bool ok, string message) SetLaunchAtLogin(bool enabled)
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKeyPath, true)
                            ?? Registry.CurrentUser.CreateSubKey(RunKeyPath);
            if (enabled)
            {
                var exe = Environment.ProcessPath ?? "";
                if (string.IsNullOrEmpty(exe)) return (false, "无法确定当前程序路径");
                var command = $"\"{exe}\"";
                key.SetValue(RunValueName, command, RegistryValueKind.String);
                return (true, $"已开启开机自启: {command}");
            }
            key.DeleteValue(RunValueName, false);
            return (true, "已关闭开机自启");
        }
        catch (Exception ex)
        {
            return (false, $"操作注册表失败: {ex.Message}");
        }
    }
}

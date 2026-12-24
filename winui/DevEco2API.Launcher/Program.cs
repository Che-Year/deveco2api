using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

namespace DevEco2API.Launcher;

/// <summary>
/// One-click launcher for the self-contained WinUI 3 build.
/// The full WinUI 3 distribution (frontend + bundled Python backend) is embedded as a solid
/// LZMA2 payload.7z and 7zr.exe is embedded too, so the machine needs nothing installed.
/// Payload is installed once into the stable directory
/// %LOCALAPPDATA%\DevEco2API\WinUI3\app (same path across upgrades, so "start at login"
/// points at a stable UI executable), then DevEco2API.exe is started from there.
/// </summary>
internal static class Program
{
    private const string StableAppFolder = "app";
    private const string MarkerName = ".payload-ok";

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

    [STAThread]
    private static int Main()
    {
        try
        {
            return Run();
        }
        catch (Exception ex)
        {
            MessageBoxW(IntPtr.Zero, "启动失败：\n" + ex.Message, "DevEco2API", 0x10);
            return 1;
        }
    }

    private static Stream OpenResource(System.Reflection.Assembly assembly, string name)
        => assembly.GetManifestResourceStream(name)
           ?? throw new InvalidOperationException("安装包损坏：缺少内置 " + name);

    private static void CopyResource(System.Reflection.Assembly assembly, string name, string destination)
    {
        using var input = OpenResource(assembly, name);
        using var output = new FileStream(destination, FileMode.Create, FileAccess.Write, FileShare.None);
        input.CopyTo(output);
    }

    private static bool IsInstalled(string appDir, string payloadHash)
    {
        try
        {
            var marker = Path.Combine(appDir, MarkerName);
            var exe = Path.Combine(appDir, "DevEco2API.exe");
            return File.Exists(exe) && File.Exists(marker) &&
                   File.ReadAllText(marker).Trim() == payloadHash;
        }
        catch
        {
            return false;
        }
    }

    private static int Run()
    {
        var assembly = typeof(Program).Assembly;
        string payloadHash;
        using (var hashStream = OpenResource(assembly, "payload.7z"))
        {
            payloadHash = Convert.ToHexString(SHA256.HashData(hashStream)).ToLowerInvariant()[..16];
        }

        var cacheRoot = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "DevEco2API", "WinUI3");
        var stableDir = Path.Combine(cacheRoot, StableAppFolder);
        Directory.CreateDirectory(cacheRoot);

        string launchDir;
        if (IsInstalled(stableDir, payloadHash))
        {
            launchDir = stableDir;
        }
        else
        {
            var tempRoot = Path.Combine(cacheRoot, "extract-" + Guid.NewGuid().ToString("N"));
            var extractDir = Path.Combine(tempRoot, StableAppFolder);
            Directory.CreateDirectory(extractDir);
            try
            {
                Extract(assembly, tempRoot, extractDir);
                File.WriteAllText(Path.Combine(extractDir, MarkerName), payloadHash);

                if (Directory.Exists(stableDir))
                {
                    try
                    {
                        Directory.Delete(stableDir, recursive: true);
                    }
                    catch (Exception)
                    {
                        // The previous version is still running from the stable folder. Keep this
                        // launch working from a temporary versioned folder; the next normal launch
                        // will install into the stable folder again.
                        var fallbackDir = Path.Combine(
                            cacheRoot, "run-" + payloadHash + "-" + Guid.NewGuid().ToString("N")[..8]);
                        Directory.Move(extractDir, fallbackDir);
                        launchDir = fallbackDir;
                        TryDeleteDirectory(tempRoot);
                        CleanupOldCache(cacheRoot, Path.GetFileName(fallbackDir));
                        return Launch(Path.Combine(fallbackDir, "DevEco2API.exe"), fallbackDir);
                    }
                }

                Directory.Move(extractDir, stableDir);
                launchDir = stableDir;
            }
            finally
            {
                TryDeleteDirectory(tempRoot);
            }
        }

        CleanupOldCache(cacheRoot, Path.GetFileName(launchDir));
        return Launch(Path.Combine(launchDir, "DevEco2API.exe"), launchDir);
    }

    private static void Extract(System.Reflection.Assembly assembly, string tempRoot, string extractDir)
    {
        var sevenZip = Path.Combine(tempRoot, "7zr.exe");
        var payloadPath = Path.Combine(tempRoot, "payload.7z");
        CopyResource(assembly, "7zr.exe", sevenZip);
        CopyResource(assembly, "payload.7z", payloadPath);

        var psi = new ProcessStartInfo
        {
            FileName = sevenZip,
            WorkingDirectory = tempRoot,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        foreach (var arg in new[] { "x", payloadPath, "-o" + extractDir, "-y", "-bso0", "-bsp0" })
        {
            psi.ArgumentList.Add(arg);
        }
        using var proc = Process.Start(psi)
                         ?? throw new InvalidOperationException("无法启动内置解压组件");
        var stdoutTask = proc.StandardOutput.ReadToEndAsync();
        var stderrTask = proc.StandardError.ReadToEndAsync();
        proc.WaitForExit();
        var stderr = stderrTask.GetAwaiter().GetResult();
        _ = stdoutTask.GetAwaiter().GetResult();
        if (proc.ExitCode != 0)
        {
            throw new InvalidOperationException(
                $"解压内置安装包失败（退出码 {proc.ExitCode}）：{stderr.Trim()}");
        }
    }

    private static void TryDeleteDirectory(string path)
    {
        try { if (Directory.Exists(path)) Directory.Delete(path, recursive: true); } catch { }
    }

    private static void CleanupOldCache(string cacheRoot, string keepName)
    {
        try
        {
            foreach (var dir in Directory.GetDirectories(cacheRoot))
            {
                var name = Path.GetFileName(dir);
                if (name == keepName || name == StableAppFolder) continue;
                if (name.Length == 16 || name.StartsWith("extract-", StringComparison.Ordinal) ||
                    name.StartsWith("run-", StringComparison.Ordinal))
                {
                    TryDeleteDirectory(dir);
                }
            }
        }
        catch { }
    }

    private static int Launch(string exePath, string workingDirectory)
    {
        Process.Start(new ProcessStartInfo
        {
            FileName = exePath,
            WorkingDirectory = workingDirectory,
            UseShellExecute = true,
        });
        return 0;
    }
}

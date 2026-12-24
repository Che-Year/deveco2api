using System.Diagnostics;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

namespace DevEco2API.Launcher;

/// <summary>
/// One-click launcher for the self-contained WinUI 3 build.
/// The full WinUI 3 distribution (frontend + bundled Python backend) is embedded as payload.zip.
/// On first launch (or after upgrading) it is extracted once into
/// %LOCALAPPDATA%\DevEco2API\WinUI3\&lt;payload hash&gt; and then DevEco2API.exe is started.
/// Later launches reuse the cached extraction and start immediately.
/// </summary>
internal static class Program
{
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

    private static int Run()
    {
        var assembly = typeof(Program).Assembly;
        string payloadHash;
        using (var hashStream = assembly.GetManifestResourceStream("payload.zip")
                                ?? throw new InvalidOperationException("安装包损坏：缺少内置 payload.zip"))
        {
            payloadHash = Convert.ToHexString(SHA256.HashData(hashStream)).ToLowerInvariant()[..16];
        }

        var cacheRoot = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "DevEco2API", "WinUI3");
        var targetDir = Path.Combine(cacheRoot, payloadHash);
        var targetExe = Path.Combine(targetDir, "DevEco2API.exe");
        var marker = Path.Combine(targetDir, ".payload-ok");

        if (!File.Exists(targetExe) || !File.Exists(marker))
        {
            Directory.CreateDirectory(cacheRoot);
            var tempDir = Path.Combine(cacheRoot, "extract-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tempDir);
            try
            {
                using var payload = assembly.GetManifestResourceStream("payload.zip")
                                    ?? throw new InvalidOperationException("安装包损坏：缺少内置 payload.zip");
                using var archive = new ZipArchive(payload, ZipArchiveMode.Read);
                archive.ExtractToDirectory(tempDir);
                File.WriteAllText(Path.Combine(tempDir, ".payload-ok"), payloadHash);
                if (Directory.Exists(targetDir))
                {
                    try { Directory.Delete(targetDir, recursive: true); }
                    catch (Exception)
                    {
                        // Another launcher instance may have just finished extracting; use it if valid.
                        if (File.Exists(targetExe) && File.Exists(marker))
                        {
                            Directory.Delete(tempDir, recursive: true);
                            return Launch(targetExe, targetDir);
                        }
                        throw;
                    }
                }
                try
                {
                    Directory.Move(tempDir, targetDir);
                }
                catch (IOException)
                {
                    if (!File.Exists(targetExe) || !File.Exists(marker)) throw;
                    try { Directory.Delete(tempDir, recursive: true); } catch { }
                }
            }
            catch
            {
                try { if (Directory.Exists(tempDir)) Directory.Delete(tempDir, recursive: true); } catch { }
                throw;
            }
        }

        // Best-effort cleanup of old cached versions from earlier launchers.
        try
        {
            foreach (var dir in Directory.GetDirectories(cacheRoot))
            {
                var name = Path.GetFileName(dir);
                if (name.Length == 16 && name != payloadHash && !name.StartsWith("extract-", StringComparison.Ordinal))
                {
                    try { Directory.Delete(dir, recursive: true); } catch { }
                }
            }
        }
        catch { }

        return Launch(targetExe, targetDir);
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

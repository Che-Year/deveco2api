using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

namespace DevEco2API.Launcher;

/// <summary>
/// One-click launcher for the self-contained WinUI 3 build.
/// The full WinUI 3 distribution (frontend + bundled Python backend) is embedded as a solid
/// LZMA2 payload.7z (much smaller than a deflated ZIP). 7zr.exe is embedded too, so the
/// machine still needs nothing installed. On first launch (or after upgrading), the payload
/// is extracted once into %LOCALAPPDATA%\DevEco2API\WinUI3\&lt;payload hash&gt; and then
/// DevEco2API.exe is started. Later launches reuse the cache and start immediately.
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

    private static Stream OpenResource(System.Reflection.Assembly assembly, string name)
        => assembly.GetManifestResourceStream(name)
           ?? throw new InvalidOperationException("安装包损坏：缺少内置 " + name);

    private static void CopyResource(System.Reflection.Assembly assembly, string name, string destination)
    {
        using var input = OpenResource(assembly, name);
        using var output = new FileStream(destination, FileMode.Create, FileAccess.Write, FileShare.None);
        input.CopyTo(output);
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
        var targetDir = Path.Combine(cacheRoot, payloadHash);
        var targetExe = Path.Combine(targetDir, "DevEco2API.exe");
        var marker = Path.Combine(targetDir, ".payload-ok");

        if (!File.Exists(targetExe) || !File.Exists(marker))
        {
            Directory.CreateDirectory(cacheRoot);
            var tempRoot = Path.Combine(cacheRoot, "extract-" + Guid.NewGuid().ToString("N"));
            var extractDir = Path.Combine(tempRoot, "app");
            Directory.CreateDirectory(extractDir);
            try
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
                foreach (var arg in new[]
                         {
                             "x", payloadPath, "-o" + extractDir, "-y", "-bso0", "-bsp0",
                         })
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

                File.WriteAllText(Path.Combine(extractDir, ".payload-ok"), payloadHash);
                if (Directory.Exists(targetDir))
                {
                    try { Directory.Delete(targetDir, recursive: true); }
                    catch (Exception)
                    {
                        // Another launcher instance may have just finished extracting; use it if valid.
                        if (File.Exists(targetExe) && File.Exists(marker))
                        {
                            return Launch(targetExe, targetDir);
                        }
                        throw;
                    }
                }
                try
                {
                    Directory.Move(extractDir, targetDir);
                }
                catch (IOException)
                {
                    if (!File.Exists(targetExe) || !File.Exists(marker)) throw;
                }
            }
            catch
            {
                throw;
            }
            finally
            {
                try { if (Directory.Exists(tempRoot)) Directory.Delete(tempRoot, recursive: true); } catch { }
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

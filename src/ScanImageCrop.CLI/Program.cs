using System.Diagnostics;
using System.Text.Json;

try
{
    var root = AppContext.BaseDirectory;
    var start = new ProcessStartInfo(Path.Combine(root, "runtime", "python", "python.exe"))
    {
        UseShellExecute = false
    };
    foreach (var arg in new[] { "-B", "-X", "utf8", "-m", "scanimagecrop", "--app-root", root }.Concat(args))
        start.ArgumentList.Add(arg);
    using var process = Process.Start(start) ?? throw new Exception("无法启动本地 Python");
    process.WaitForExit();
    return process.ExitCode;
}
catch (Exception ex)
{
    Console.WriteLine(JsonSerializer.Serialize(new { status="error", reason_code="STARTUP_FAILED", detail=ex.Message }));
    return 21;
}

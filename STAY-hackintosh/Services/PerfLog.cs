using System.Diagnostics;

namespace StayHackintosh.Services;

/// <summary>
/// 启动性能埋点：把「进程创建 → 窗口可见 → 后台收敛」这条链路上的每个关键节点
/// 记进 %LOCALAPPDATA%\STAY-hackintosh\perf.log，便于定量优化而不是凭感觉调参。
///
/// 每一行格式：
///   [  123.4 ms | cpu   88.0 ms | ws 121 MB] LABEL
///   ├ 123.4 ms  : 距进程创建的时间（进程启动前的 .NET 运行时开销也算进来）
///   ├ cpu       : 进程累计 CPU 时间（多线程会大于墙钟时间）
///   └ ws        : 工作集内存
/// </summary>
public static class PerfLog
{
    private static readonly DateTime ProcStart = SafeStartTime();
    private static readonly string Dir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh");
    private static readonly string LogPath = Path.Combine(Dir, "perf.log");
    private static readonly object Gate = new();
    private static StreamWriter? _writer;
    private static bool _enabled = true;

    /// <summary>设 STAY_PERF=1 可开启埋点，避免影响正式使用。</summary>
    public static bool Enabled
    {
        get => _enabled;
        set => _enabled = value;
    }

    static PerfLog()
    {
        try
        {
            // 默认关闭：埋点本身要写文件，为了「秒开」不在正式启动路径上留 IO。
            // 需要排查启动性能时用 STAY_PERF=1 启动即可（再加 STAY_PERF_SAMPLE=1 开线程采样）。
            _enabled = Environment.GetEnvironmentVariable("STAY_PERF") == "1";
        }
        catch { }
    }

    private static DateTime SafeStartTime()
    {
        try { return Process.GetCurrentProcess().StartTime; }
        catch { return DateTime.Now; }
    }

    /// <summary>打一个时间点。</summary>
    public static void Mark(string label)
    {
        if (!_enabled) return;
        try
        {
            var elapsed = (DateTime.Now - ProcStart).TotalMilliseconds;
            double cpu = 0;
            long ws = 0;
            try
            {
                var p = Process.GetCurrentProcess();
                cpu = p.TotalProcessorTime.TotalMilliseconds;
                ws = p.WorkingSet64 / 1024 / 1024;
            }
            catch { }
            string line = $"[{elapsed,9:F1} ms | cpu {cpu,8:F1} ms | ws {ws,4} MB] {label}";

            lock (Gate)
            {
                _writer ??= OpenWriter();
                _writer?.WriteLine(line);
                _writer?.Flush();
            }
        }
        catch { }
    }

    private static StreamWriter OpenWriter()
    {
        Directory.CreateDirectory(Dir);
        var w = new StreamWriter(new FileStream(LogPath, FileMode.Append, FileAccess.Write,
            FileShare.ReadWrite | FileShare.Delete), new System.Text.UTF8Encoding(false))
        { AutoFlush = true };
        w.WriteLine(LocalizationService.Lf("--- {0:yyyy-MM-dd HH:mm:ss.fff} 启动会话 ---", DateTime.Now));
        return w;
    }

    /// <summary>
    /// 在后台采样一段时间的 CPU / 内存曲线，用来定位「窗口已经出现但进程还在狂烧 CPU」的情况。
    /// 同时记录每个线程的 CPU 增量，能区分是 UI 线程、XAML 渲染线程还是 .NET 线程池在忙。
    ///
    /// 线程枚举本身有开销，默认不开；需要排查时用 STAY_PERF_SAMPLE=1 启动即可。
    /// </summary>
    public static void StartSampler(int durationMs = 8000, int intervalMs = 250)
    {
        if (!_enabled) return;
        try
        {
            if (Environment.GetEnvironmentVariable("STAY_PERF_SAMPLE") != "1") return;
        }
        catch { return; }
        var mainThreadId = Environment.CurrentManagedThreadId;
        var t = new Thread(() =>
        {
            var sw = Stopwatch.StartNew();
            var prev = new Dictionary<int, long>();
            while (sw.ElapsedMilliseconds < durationMs)
            {
                Thread.Sleep(intervalMs);
                try
                {
                    var p = Process.GetCurrentProcess();
                    var now = new Dictionary<int, long>();
                    foreach (ProcessThread th in p.Threads)
                    {
                        try { now[th.Id] = th.TotalProcessorTime.Ticks; } catch { }
                    }
                    var deltas = new List<(int id, long ms)>();
                    foreach (var kv in now)
                    {
                        if (prev.TryGetValue(kv.Key, out var old))
                            deltas.Add((kv.Key, (kv.Value - old) / TimeSpan.TicksPerMillisecond));
                    }
                    prev = now;
                    deltas.Sort((a, b) => b.ms.CompareTo(a.ms));
                    var top = string.Join(", ", deltas.Take(4).Select(d =>
                        $"t{d.id}{(d.id == mainThreadId ? "(ui)" : "")}={d.ms}ms"));
                    Mark($"SAMPLE t={sw.ElapsedMilliseconds}ms cpu={p.TotalProcessorTime.TotalMilliseconds:F0}ms "
                         + $"ws={p.WorkingSet64 / 1024 / 1024}MB thr={p.Threads.Count} top[{top}]");
                }
                catch { }
            }
        })
        { IsBackground = true, Name = "PerfSampler" };
        t.Start();
    }
}

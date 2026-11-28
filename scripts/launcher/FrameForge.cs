// FrameForge.exe, the portable build's console launcher: runs the bundled Python on
// `-I -m frameforge <arguments>` with FRAMEFORGE_ROOT set to its folder (so plugins\ is found),
// sharing this console/pipes and returning FrameForge's exit code. The child is tied to this process
// with a job object, so killing FrameForge.exe (e.g. a caller's Cancel) also stops the work.
// Built by scripts/build_portable.py with the csc.exe Windows ships.
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;

static class Launcher
{
    static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string python = Path.Combine(root, "runtime", "python.exe");
        if (!File.Exists(python))
        {
            Console.Error.WriteLine("FrameForge: Python wasn't found at " + python + ". Unpack the whole folder again.");
            return 1;
        }
        var info = new ProcessStartInfo(python)
        {
            Arguments = "-I -m frameforge " + string.Join(" ", args.Select(Quote)),
            UseShellExecute = false,
        };
        info.EnvironmentVariables["FRAMEFORGE_ROOT"] = root;
        try
        {
            using (var process = Process.Start(info))
            {
                Job.Attach(process);
                // Ctrl+C reaches the child through the shared console; the launcher just waits.
                Console.CancelKeyPress += (sender, e) => e.Cancel = true;
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("FrameForge didn't start: " + e.Message);
            return 1;
        }
    }

    // Windows command-line quoting (CommandLineToArgvW rules).
    static string Quote(string arg)
    {
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0)
            return arg;
        var sb = new System.Text.StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') sb.Append('\\', slashes * 2 + 1).Append('"');
            else sb.Append('\\', slashes).Append(c);
            slashes = 0;
        }
        sb.Append('\\', slashes * 2).Append('"');
        return sb.ToString();
    }
}

static class Job
{
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimits
    {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IoCounters { public ulong a, b, c, d, e, f; }

    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimits
    {
        public BasicLimits Basic;
        public IoCounters Io;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    const uint KillOnJobClose = 0x2000;
    const int ExtendedLimitInformation = 9;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll")]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedLimits info, uint length);

    [DllImport("kernel32.dll")]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    static IntPtr handle; // kept open for the launcher's lifetime; closing it (exit/kill) ends the child

    public static void Attach(Process process)
    {
        handle = CreateJobObject(IntPtr.Zero, null);
        if (handle == IntPtr.Zero) return;
        var limits = new ExtendedLimits();
        limits.Basic.LimitFlags = KillOnJobClose;
        SetInformationJobObject(handle, ExtendedLimitInformation, ref limits, (uint)Marshal.SizeOf(limits));
        AssignProcessToJobObject(handle, process.Handle);
    }
}

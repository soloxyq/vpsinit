using System;
using System.Collections;
using System.Collections.Generic;
using System.Collections.Specialized;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

namespace XqWinTunTray
{
    internal static class NativeMethods
    {
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        public static extern bool DestroyIcon(IntPtr handle);

        [DllImport("dwmapi.dll")]
        public static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)]
        public static extern int SetWindowTheme(IntPtr hWnd, string pszSubAppName, string pszSubIdList);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr OpenProcess(int desiredAccess, bool inheritHandle, int processId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder exeName, ref int size);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr handle);

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct PROCESSENTRY32
        {
            public int dwSize, cntUsage, th32ProcessID;
            public IntPtr th32DefaultHeapID;
            public int th32ModuleID, cntThreads, th32ParentProcessID, pcPriClassBase, dwFlags;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
            public string szExeFile;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr CreateToolhelp32Snapshot(uint flags, int pid);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool Process32First(IntPtr snapshot, ref PROCESSENTRY32 entry);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool Process32Next(IntPtr snapshot, ref PROCESSENTRY32 entry);

        [DllImport("kernel32.dll")]
        public static extern bool ProcessIdToSessionId(int pid, out int sessionId);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CancelIoEx(SafeHandle hFile, IntPtr lpOverlapped);

        [StructLayout(LayoutKind.Sequential)]
        public struct SERVICE_STATUS_PROCESS
        {
            public int dwServiceType;
            public int dwCurrentState;
            public int dwControlsAccepted;
            public int dwWin32ExitCode;
            public int dwServiceSpecificExitCode;
            public int dwCheckPoint;
            public int dwWaitHint;
            public int dwProcessId;
            public int dwServiceFlags;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct UNICODE_STRING
        {
            public ushort Length;
            public ushort MaximumLength;
            public IntPtr Buffer;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct SYSTEM_PROCESS_INFORMATION_HEAD
        {
            public uint NextEntryOffset;
            public uint NumberOfThreads;
            public long WorkingSetPrivateSize;
            public uint HardFaultCount;
            public uint NumberOfThreadsHighWatermark;
            public ulong CycleTime;
            public long CreateTime;
            public long UserTime;
            public long KernelTime;
            public UNICODE_STRING ImageName;
            public int BasePriority;
            public IntPtr UniqueProcessId;
        }

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr OpenSCManager(string machineName, string databaseName, uint dwAccess);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr OpenService(IntPtr hSCManager, string lpServiceName, uint dwDesiredAccess);

        [DllImport("advapi32.dll", SetLastError = true)]
        public static extern bool QueryServiceStatusEx(IntPtr hService, int infoLevel, out SERVICE_STATUS_PROCESS lpBuffer, int cbBufSize, out int pcbBytesNeeded);

        [DllImport("advapi32.dll", SetLastError = true)]
        public static extern bool CloseServiceHandle(IntPtr hSCObject);

        [StructLayout(LayoutKind.Sequential)]
        public struct EVENT_TRACE_PROPERTIES
        {
            public uint BufferSize;
            public uint ProviderId;
            public ulong HistoricalContext;
            public long TimeStamp;
            public Guid SessionGuid;
            public uint ClientContext;
            public uint Flags;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 14)]
            public uint[] Settings;
            public IntPtr LoggerThreadId;
            public uint LogFileNameOffset;
            public uint LoggerNameOffset;
        }

        [DllImport("advapi32.dll", EntryPoint = "ControlTraceW", CharSet = CharSet.Unicode)]
        public static extern uint ControlTrace(ulong traceHandle, string instanceName, IntPtr properties, uint controlCode);

        [DllImport("ntdll.dll")]
        public static extern int NtQuerySystemInformation(int systemInformationClass, IntPtr systemInformation, int systemInformationLength, out int returnLength);

        public const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        public const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        public const int DWMWA_CAPTION_COLOR = 35;
        public const int DWMWA_TEXT_COLOR = 36;
        public const int DWMWCP_ROUND = 2;

        public static void EnableDpiAwareness()
        {
            try
            {
                // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (IntPtr)(-4)
                if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
            }
            catch { }
            try { SetProcessDPIAware(); } catch { }
        }
    }

    internal static class Program
    {
        public const string ServiceName = "ProxiFyreService";
        public static readonly string ConfigPath = Path.Combine(
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "ProxiFyre"),
            "app-config.json");
        public static readonly string OfficialUiPath = Path.Combine(
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "ProxiFyre"),
            "ProxiFyreUI.exe");
        private const string MutexName = @"Local\XqWinTunTray_Singleton_v1";
        private const string ShowEventName = @"Local\XqWinTunTray_ShowEvent_v1";
        private const string StopNoticeEventName = @"Local\XqWinTunTray_StopNotice_v1";

        [STAThread]
        private static void Main(string[] args)
        {
            bool openNow = false;
            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    if (string.Equals(args[i], "--open", StringComparison.OrdinalIgnoreCase))
                        openNow = true;
                }
            }

            bool createdNew;
            using (Mutex mutex = new Mutex(true, MutexName, out createdNew))
            {
                if (!createdNew)
                {
                    if (openNow)
                    {
                        try
                        {
                            using (EventWaitHandle ev = EventWaitHandle.OpenExisting(ShowEventName))
                            {
                                ev.Set();
                            }
                        }
                        catch { }
                    }
                    return;
                }

                if (!openNow && !IsServiceRunning(includeStarting: true))
                    return;

                NativeMethods.EnableDpiAwareness();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (TrayApplicationContext ctx = new TrayApplicationContext(openNow, ShowEventName, StopNoticeEventName))
                {
                    Application.Run(ctx);
                }
            }
        }

        public static bool IsServiceRunning(bool includeStarting = false)
        {
            try
            {
                using (ServiceController sc = new ServiceController(ServiceName))
                {
                    ServiceControllerStatus status = sc.Status;
                    return status == ServiceControllerStatus.Running ||
                           (includeStarting && status == ServiceControllerStatus.StartPending);
                }
            }
            catch
            {
                return false;
            }
        }

        public static string GetLauncherPath()
        {
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(localApp, @"xq-wintun\xq-tun-run.exe");
        }

        public static string GetControlScriptPath()
        {
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(localApp, @"xq-wintun\xq_wintun.ps1");
        }

        public static string FindPwsh()
        {
            if (File.Exists(ConfigHelper.ElevatedPwshPath)) return ConfigHelper.ElevatedPwshPath;
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
            foreach (string dir in pathEnv.Split(Path.PathSeparator))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                try
                {
                    string candidate = Path.Combine(dir.Trim(), "pwsh.exe");
                    if (File.Exists(candidate)) return candidate;
                }
                catch { }
            }
            return null;
        }

        public static readonly string[] SupportedRegions = new[] { "US", "SG", "JP", "HK", "DE", "UK", "KR" };

        public static bool IsSupportedRegion(string region)
        {
            if (string.IsNullOrEmpty(region)) return false;
            for (int i = 0; i < SupportedRegions.Length; i++)
                if (string.Equals(SupportedRegions[i], region, StringComparison.Ordinal)) return true;
            return false;
        }

        // 托盘只拼命令，地区/路由设置与启动前检查都由 xq_wintun shell 完成。
        public static string BuildShellArguments(string scriptPath, string region)
        {
            return BuildShellArguments(scriptPath, region, null);
        }

        public static string BuildShellArguments(string scriptPath, string region, string routeName)
        {
            if (region == null) region = "";
            if (region != "" && !IsSupportedRegion(region))
                throw new ArgumentException("Unsupported region: " + region);
            if (routeName == null) routeName = "";
            if (routeName != "" && !MihomoApiClient.IsValidRouteName(routeName))
                throw new ArgumentException("Unsupported route name: " + routeName);
            string command = "$script:XqTrayShellCompleted = $false; try { . " + QuoteScriptPath(scriptPath) + "; xq_wintun shell";
            if (routeName != "") command += " -Route " + routeName;
            if (region != "") command += " -" + region;
            // 启动前被脚本拒绝时保留具体报错；用户正常退出子会话时直接关窗。
            command += " } catch { Write-Host $_.Exception.Message -ForegroundColor Red }" +
                       " finally { if (!$script:XqTrayShellCompleted) { $null = Read-Host '未能打开代理终端，按回车关闭' } }";
            return "-NoLogo -NoProfile -Command \"" + command + "\"";
        }

        private static string QuoteScriptPath(string scriptPath)
        {
            // PowerShell 把 ' ‘ ’ ‚ ‛ 都当作单引号，每个都要加倍转义。
            return "'" + Regex.Replace(scriptPath, "['\u2018\u2019\u201A\u201B]", "$0$0") + "'";
        }

        // 版本 5 增加 route verify -Json。
        public const string TrayApiMarker = "# xq_wintun-tray-api: 5";

        internal static ProcessStartInfo BuildVerifyStartInfo(string pwsh, string scriptPath)
        {
            return BuildVerifyStartInfo(pwsh, scriptPath, null);
        }

        internal static ProcessStartInfo BuildVerifyStartInfo(string pwsh, string scriptPath, string routeName)
        {
            if (!string.IsNullOrEmpty(routeName) && !MihomoApiClient.IsValidRouteName(routeName))
                throw new ArgumentException("Unsupported route name: " + routeName);
            string command = ". " + QuoteScriptPath(scriptPath) + "; xq_wintun route verify" +
                (string.IsNullOrEmpty(routeName) ? "" : " " + routeName) + " -Json";
            string args = "-NoLogo -NoProfile -NonInteractive -Command \"" + command + "\"";
            ProcessStartInfo psi = new ProcessStartInfo(pwsh, args);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            // 只去掉会话标记，脚本才会经各启动壳探测。XQ_WINTUN_ROUTES_FILE 等覆盖项保留，与托盘读取同一份配置。
            PrepareShellEnvironment(psi.EnvironmentVariables);
            return psi;
        }

        public static bool IsControlScriptCompatible(string path)
        {
            try
            {
                foreach (string line in File.ReadAllLines(path))
                    if (line.Trim() == TrayApiMarker) return true;
            }
            catch { }
            return false;
        }

        // 托盘可能是从 [TUN] 会话里启动的，新终端不能继承会话标记、路由和地区变量。
        public static void PrepareShellEnvironment(StringDictionary env)
        {
            env.Remove("XQ_WINTUN_ACTIVE");
            env.Remove("XQ_WINTUN_ROOT_PID");
            env.Remove("XQ_WINTUN_ROUTE");
            env.Remove("XQ_WINTUN_PORT");
            if (env.ContainsKey("XQ_WINTUN_REGION"))
            {
                foreach (string name in new[] { "XQ_WINTUN_REGION", "TZ", "LANG", "LC_ALL", "LC_CTYPE" })
                    env.Remove(name);
            }
        }
    }

    internal sealed class SessionProcess
    {
        public int Pid, ParentPid, SessionId;
        public string Name;
        public DateTime StartedUtc;
    }

    internal sealed class SessionRow
    {
        public int Pid, Port, Descendants;
        public string Label, Programs, Duration;
        public bool Main;
    }

    internal sealed class SessionTreeNode
    {
        internal int Pid;
        internal int ParentPid;
        internal int Depth;
        internal string Name;
        internal DateTime StartedUtc;
        internal bool IsLauncher;
    }

    internal static class SessionDashboard
    {
        private static readonly Regex Launcher = new Regex(@"\Axq-tun-run(?:-([0-9]{1,5}))?\.exe\z", RegexOptions.IgnoreCase);
        private static readonly object SnapshotGate = new object();
        private static List<SessionProcess> _lastSnapshot = new List<SessionProcess>();
        private static int _lastSessionId;
        // 从同一快照构建单个 [TUN] 根的树。启动壳作为普通节点保留，循环和 PID 重用的旧父子边被截断。
        internal static List<SessionTreeNode> BuildProcessTree(IEnumerable<SessionProcess> processes, int rootPid, int sessionId)
        {
            List<SessionProcess> all = (processes ?? Enumerable.Empty<SessionProcess>()).Where(p => p != null && p.SessionId == sessionId).ToList();
            Dictionary<int, SessionProcess> byPid = all.GroupBy(p => p.Pid).ToDictionary(g => g.Key, g => g.First());
            SessionProcess root;
            if (!byPid.TryGetValue(rootPid, out root)) return new List<SessionTreeNode>();
            Dictionary<int, List<SessionProcess>> children = all.GroupBy(p => p.ParentPid)
                .ToDictionary(g => g.Key, g => g.OrderBy(p => p.Pid).ToList());
            List<SessionTreeNode> output = new List<SessionTreeNode>();
            Action<SessionProcess, int, HashSet<int>> visit = null;
            visit = delegate (SessionProcess p, int depth, HashSet<int> path)
            {
                if (!path.Add(p.Pid)) return;
                Match m = Launcher.Match(p.Name ?? "");
                output.Add(new SessionTreeNode { Pid = p.Pid, ParentPid = p.ParentPid, Depth = depth,
                    Name = p.Name ?? "", StartedUtc = p.StartedUtc, IsLauncher = m.Success });
                List<SessionProcess> next;
                if (children.TryGetValue(p.Pid, out next))
                {
                    foreach (SessionProcess child in next)
                    {
                        if (child.StartedUtc != DateTime.MinValue && p.StartedUtc != DateTime.MinValue && child.StartedUtc < p.StartedUtc) continue;
                        visit(child, depth + 1, new HashSet<int>(path));
                    }
                }
            };
            visit(root, 0, new HashSet<int>());
            return output;
        }

        internal static List<SessionTreeNode> GetLastProcessTree(int rootPid)
        {
            List<SessionProcess> snapshot;
            int sessionId;
            lock (SnapshotGate)
            {
                snapshot = _lastSnapshot.ToList();
                sessionId = _lastSessionId;
            }
            return BuildProcessTree(snapshot, rootPid, sessionId);
        }

        // 每个普通进程只归到最近的启动壳。时间未知时保留父子关系，已知子早于父时截断。
        internal static List<SessionRow> BuildRows(IEnumerable<SessionProcess> processes, int sessionId, int trayPid,
            int mainPort, IEnumerable<RouteEntry> routes, DateTime nowUtc, out bool trayInside)
        {
            trayInside = false;
            var current = processes.Where(p => p.SessionId == sessionId).ToDictionary(p => p.Pid);
            var roots = new Dictionary<int, SessionRow>();
            var programs = new Dictionary<int, List<string>>();
            foreach (SessionProcess p in current.Values)
            {
                Match match = Launcher.Match(p.Name);
                if (!match.Success) continue;
                bool main = !match.Groups[1].Success;
                int port = main ? mainPort : int.Parse(match.Groups[1].Value);
                if (!main && (port < 1 || port > 65535)) continue;
                RouteEntry route = routes.FirstOrDefault(r => r.Port == port);
                TimeSpan age = nowUtc - p.StartedUtc;
                roots[p.Pid] = new SessionRow {
                    Main = main, Pid = p.Pid, Port = port,
                    Label = main ? "主出口" : route == null ? ":" + port : route.Name,
                    Duration = p.StartedUtc == DateTime.MinValue || age < TimeSpan.Zero ? "—" :
                        string.Format("{0}:{1:00}:{2:00}", (int)age.TotalHours, age.Minutes, age.Seconds)
                };
                programs[p.Pid] = new List<string>();
            }
            foreach (SessionProcess p in current.Values)
            {
                if (roots.ContainsKey(p.Pid)) continue;
                var seen = new HashSet<int>();
                SessionProcess child = p, parent;
                while (seen.Add(child.Pid) && current.TryGetValue(child.ParentPid, out parent))
                {
                    if (child.StartedUtc != DateTime.MinValue && child.StartedUtc < parent.StartedUtc) break;
                    if (p.Pid == trayPid && parent.Name.StartsWith("xq-tun-run", StringComparison.OrdinalIgnoreCase)
                        && parent.Name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) trayInside = true;
                    SessionRow root;
                    if (roots.TryGetValue(parent.Pid, out root))
                    {
                        root.Descendants++;
                        if (child == p)
                            programs[parent.Pid].Add(Regex.Replace(p.Name, @"\.exe\z", "", RegexOptions.IgnoreCase));
                        break;
                    }
                    child = parent;
                }
            }
            foreach (SessionRow root in roots.Values)
            {
                root.Programs = string.Join("、", programs[root.Pid].GroupBy(n => n, StringComparer.OrdinalIgnoreCase)
                    .Select(g => g.Key + (g.Count() > 1 ? "×" + g.Count() : "")));
            }
            return roots.Values.OrderByDescending(r => r.Main).ThenBy(r => r.Port).ThenBy(r => r.Pid).ToList();
        }

        internal static List<SessionRow> Capture(out bool trayInside)
        {
            int sessionId, trayPid;
            using (Process me = Process.GetCurrentProcess()) { sessionId = me.SessionId; trayPid = me.Id; }
            var processes = new List<SessionProcess>();
            IntPtr snapshot = NativeMethods.CreateToolhelp32Snapshot(2 /* TH32CS_SNAPPROCESS */, 0);
            if (snapshot == new IntPtr(-1)) throw new System.ComponentModel.Win32Exception();
            try
            {
                var entry = new NativeMethods.PROCESSENTRY32();
                entry.dwSize = Marshal.SizeOf(entry);
                if (!NativeMethods.Process32First(snapshot, ref entry)) throw new System.ComponentModel.Win32Exception();
                do
                {
                    int sid;
                    if (NativeMethods.ProcessIdToSessionId(entry.th32ProcessID, out sid) && sid == sessionId)
                        processes.Add(new SessionProcess { Pid = entry.th32ProcessID, ParentPid = entry.th32ParentProcessID,
                            Name = entry.szExeFile, SessionId = sid });
                } while (NativeMethods.Process32Next(snapshot, ref entry));
                if (Marshal.GetLastWin32Error() != 18 /* ERROR_NO_MORE_FILES */)
                    throw new System.ComponentModel.Win32Exception();
            }
            finally { NativeMethods.CloseHandle(snapshot); }

            var times = ConfigHelper.GetProcessCreateTimesUtc();
            foreach (SessionProcess p in processes) times.TryGetValue(p.Pid, out p.StartedUtc);
            lock (SnapshotGate)
            {
                _lastSnapshot = processes.ToList();
                _lastSessionId = sessionId;
            }
            int mainPort = 0;
            string host;
            try
            {
                string endpoint = ConfigHelper.ExtractPrimaryEndpoint(File.ReadAllText(Program.ConfigPath, Encoding.UTF8));
                ConfigHelper.TrySplitEndpoint(endpoint, out host, out mainPort);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            RoutesConfig cfg;
            string error;
            string path = MihomoApiClient.GetRoutesFilePath();
            var routes = File.Exists(path) && MihomoApiClient.TryLoadRoutesConfig(path, out cfg, out error)
                ? cfg.Routes : new List<RouteEntry>();
            return BuildRows(processes, sessionId, trayPid, mainPort, routes, DateTime.UtcNow, out trayInside);
        }

    }

    internal sealed class VerifyReport
    {
        internal sealed class TargetResult
        {
            internal string Name;
            internal int Port;
            internal string Region;
            internal string UpstreamIp;
            internal string Country;
            internal string TunIp;
            internal string EndToEnd;
            internal string CountryCheck;
            internal string Result;
            internal string Note;
        }
        // route verify -Json 的字段按名称读取。只把脱敏后的展示行交给界面和剪贴板。
        private sealed class Target
        {
            public string Name { get; set; }
            public int Port { get; set; }
            public string Region { get; set; }
            public string UpstreamIp { get; set; }
            public string Country { get; set; }
            public string TunIp { get; set; }
            public string EndToEnd { get; set; }
            public string CountryCheck { get; set; }
            public string Result { get; set; }
            public string Note { get; set; }
        }

        private sealed class Envelope
        {
            public int Version { get; set; }
            public string Error { get; set; }
            public bool InSession { get; set; }
            public Target[] Targets { get; set; }
        }

        internal static readonly string[] Headers = { "目标", "端口", "地区", "上游出口", "[TUN] 出口", "结果", "说明" };
        internal readonly List<string[]> Rows = new List<string[]>();
        internal readonly List<TargetResult> Results = new List<TargetResult>();
        internal string Error;
        internal bool InSession;

        internal static string Mask(string text)
        {
            string value = Regex.Replace(text ?? "", @"(?<![\d.])(\d{1,3}\.\d{1,3})\.\d{1,3}\.\d{1,3}(?![\d.])", "$1.*.*");
            return Regex.Replace(value,
                @"(?<![0-9A-Fa-f:.])([0-9A-Fa-f.]{0,4}(?::[0-9A-Fa-f.]{0,4}){2,7}(?:%[0-9A-Za-z]+)?)(?![0-9A-Fa-f:.])",
                delegate (Match m)
                {
                    IPAddress ip;
                    string token = m.Groups[1].Value;
                    if (!IPAddress.TryParse(token, out ip) || ip.AddressFamily != AddressFamily.InterNetworkV6)
                        return m.Value;
                    byte[] b = ip.GetAddressBytes();
                    ushort firstValue = (ushort)((b[0] << 8) | b[1]);
                    ushort secondValue = (ushort)((b[2] << 8) | b[3]);
                    string first = firstValue.ToString("x", CultureInfo.InvariantCulture);
                    string second = secondValue.ToString("x", CultureInfo.InvariantCulture);
                    return string.Format(CultureInfo.InvariantCulture, "{0}:{1}:*", first, second);
                });
        }

        internal string CopyText()
        {
            StringBuilder sb = new StringBuilder();
            sb.AppendLine(string.Join("\t", Headers));
            foreach (string[] row in Rows) sb.AppendLine(string.Join("\t", row));
            return sb.ToString();
        }

        internal void RebuildRows()
        {
            Rows.Clear();
            foreach (TargetResult t in Results)
            {
                string country = ConfigHelper.FormatCountryLabel(t.Country);
                string upstream = string.IsNullOrEmpty(t.UpstreamIp) ? "—" : Mask(t.UpstreamIp);
                if (!string.IsNullOrEmpty(country)) upstream += "  " + country;
                Rows.Add(new[] {
                    string.Equals(t.Name, "main", StringComparison.OrdinalIgnoreCase) ? "主出口" : t.Name, t.Port > 0 ? t.Port.ToString() : "—",
                    string.IsNullOrEmpty(t.Region) ? "—" : t.Region, upstream,
                    string.IsNullOrEmpty(t.TunIp) ? "—" : Mask(t.TunIp), t.Result, Mask(t.Note)
                });
            }
        }

        internal static VerifyReport Parse(string stdout, string stderr)
        {
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            string[] lines = stdout.Split(new[] { '\n', '\r' }, StringSplitOptions.RemoveEmptyEntries);
            Envelope data = null;
            for (int i = lines.Length - 1; i >= 0; i--)
            {
                if (!lines[i].TrimStart().StartsWith("{", StringComparison.Ordinal)) continue;
                try { data = serializer.Deserialize<Envelope>(lines[i]); break; }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
            }
            if (data == null)
            {
                string tail = Mask(stderr).Trim();
                if (tail.Length > 400) tail = tail.Substring(tail.Length - 400);
                return new VerifyReport { Error = "无法解析自检输出。" + tail };
            }
            if (!string.IsNullOrWhiteSpace(data.Error)) return new VerifyReport { Error = Mask(data.Error) };
            if ((data.Version != 1 && data.Version != 2) || data.Targets == null || data.Targets.Length == 0)
                return new VerifyReport { Error = "自检结果格式不兼容，请更新控制脚本和托盘。" };

            VerifyReport report = new VerifyReport();
            report.InSession = data.InSession;
            foreach (Target t in data.Targets)
            {
                if (t == null || string.IsNullOrEmpty(t.Name) ||
                    (t.Result != "PASS" && t.Result != "FAIL" && t.Result != "WARN" && t.Result != "SKIP"))
                    return new VerifyReport { Error = "自检结果缺少目标或状态。" };
                string country = ConfigHelper.FormatCountryLabel(t.Country);
                string upstream = string.IsNullOrEmpty(t.UpstreamIp) ? "—" : Mask(t.UpstreamIp);
                if (!string.IsNullOrEmpty(country)) upstream += "  " + country;
                report.Rows.Add(new[] {
                    string.Equals(t.Name, "main", StringComparison.OrdinalIgnoreCase) ? "主出口" : t.Name, t.Port > 0 ? t.Port.ToString() : "—",
                    string.IsNullOrEmpty(t.Region) ? "—" : t.Region, upstream,
                    string.IsNullOrEmpty(t.TunIp) ? "—" : Mask(t.TunIp), t.Result, Mask(t.Note)
                });
                report.Results.Add(new TargetResult {
                    Name = t.Name, Port = t.Port, Region = t.Region, UpstreamIp = t.UpstreamIp,
                    Country = t.Country, TunIp = t.TunIp, EndToEnd = t.EndToEnd,
                    CountryCheck = t.CountryCheck, Result = t.Result, Note = t.Note
                });
            }
            return report;
        }

        internal static VerifyReport Run(string pwsh, string script)
        {
            return Run(pwsh, script, null);
        }

        internal static VerifyReport Run(string pwsh, string script, string routeName)
        {
            if (string.IsNullOrEmpty(pwsh)) return new VerifyReport { Error = "未找到 PowerShell 7（pwsh.exe）。" };
            if (!File.Exists(script)) return new VerifyReport { Error = "未找到控制脚本 " + script };
            if (!Program.IsControlScriptCompatible(script))
                return new VerifyReport { Error = "控制脚本与托盘版本不匹配，请更新 xq_wintun.ps1。" };
            using (Process child = Process.Start(Program.BuildVerifyStartInfo(pwsh, script, routeName)))
            {
                // 同时排空两个管道；脚本可用非零退出码报告探测失败，仍需显示整张表。
                Task<string> stdout = child.StandardOutput.ReadToEndAsync();
                Task<string> stderr = child.StandardError.ReadToEndAsync();
                if (!child.WaitForExit(60000))
                {
                    try { child.Kill(); } catch (InvalidOperationException) { }
                    return new VerifyReport { Error = "端到端自检超过 60 秒，已终止本次自检。" };
                }
                if (!Task.WaitAll(new Task[] { stdout, stderr }, 2000))
                    return new VerifyReport { Error = "读取自检输出超时。" };
                return Parse(stdout.Result, stderr.Result);
            }
        }
    }

    // 多路路由页使用的纯数据映射，界面只负责把结果绘制到行中。
    internal sealed class RouteVerifyRow
    {
        internal RouteEntry Route;
        internal VerifyReport.TargetResult Result;
        internal string Country;
        internal string Status;
    }

    internal sealed class RouteRecheckState
    {
        internal string Name;
        internal string Status;
        internal string Tooltip;
    }

    internal sealed class RouteRecheckRequest
    {
        internal string Name;
        internal int Port;
    }

    internal static class RouteVerifyMapper
    {
        internal static List<RouteVerifyRow> Map(IEnumerable<RouteEntry> routes, IEnumerable<VerifyReport.TargetResult> results)
        {
            List<RouteEntry> routeList = routes == null ? new List<RouteEntry>() : routes.ToList();
            List<VerifyReport.TargetResult> resultList = results == null ? new List<VerifyReport.TargetResult>() : results.ToList();
            var byName = resultList.Where(r => r != null && !string.IsNullOrEmpty(r.Name) && !string.Equals(r.Name, "main", StringComparison.OrdinalIgnoreCase))
                .GroupBy(r => r.Name, StringComparer.OrdinalIgnoreCase).ToDictionary(g => g.Key, g => g.First(), StringComparer.OrdinalIgnoreCase);
            var byPort = resultList.Where(r => r != null && r.Port > 0).GroupBy(r => r.Port).ToDictionary(g => g.Key, g => g.First());
            List<RouteVerifyRow> mapped = new List<RouteVerifyRow>();
            foreach (RouteEntry route in routeList)
            {
                VerifyReport.TargetResult result = null;
                if (route != null && !string.IsNullOrEmpty(route.Name)) byName.TryGetValue(route.Name, out result);
                if (result == null && route != null && route.Port > 0) byPort.TryGetValue(route.Port, out result);
                mapped.Add(new RouteVerifyRow {
                    Route = route, Result = result,
                    Country = result == null || string.IsNullOrWhiteSpace(result.Country) ? "—" : result.Country.Trim().ToUpperInvariant(),
                    Status = result == null ? "—" : (result.Result ?? "—")
                });
            }
            return mapped;
        }

        internal static string BuildSummary(IEnumerable<VerifyReport.TargetResult> results, DateTime? timestamp)
        {
            List<VerifyReport.TargetResult> all = results == null ? new List<VerifyReport.TargetResult>() : results.Where(r => r != null).ToList();
            VerifyReport.TargetResult main = all.FirstOrDefault(r => string.Equals(r.Name, "main", StringComparison.OrdinalIgnoreCase));
            var slots = all.Where(r => !string.Equals(r.Name, "main", StringComparison.OrdinalIgnoreCase)).GroupBy(r => r.Result ?? "—")
                .ToDictionary(g => g.Key, g => g.Count(), StringComparer.OrdinalIgnoreCase);
            string stamp = timestamp.HasValue ? timestamp.Value.ToString("HH:mm", CultureInfo.InvariantCulture) : "—";
            string mainCountry = string.IsNullOrWhiteSpace(main == null ? null : main.Country) ? "" : "（" + main.Country.Trim().ToUpperInvariant() + "）";
            string mainText = main == null ? "主出口 —" : "主出口 " + (main.Result ?? "—") + mainCountry;
            return string.Format(CultureInfo.InvariantCulture, "上次自检 {0} · {1} · 槽位 PASS {2} / WARN {3} / FAIL {4}", stamp, mainText,
                slots.ContainsKey("PASS") ? slots["PASS"] : 0, slots.ContainsKey("WARN") ? slots["WARN"] : 0,
                slots.ContainsKey("FAIL") ? slots["FAIL"] : 0);
        }

        internal static void RemoveTarget(List<VerifyReport.TargetResult> results, string name, int port)
        {
            if (results == null) return;
            results.RemoveAll(r => r != null &&
                ((!string.IsNullOrEmpty(name) && string.Equals(r.Name, name, StringComparison.OrdinalIgnoreCase)) ||
                 (port > 0 && r.Port == port)));
        }

        internal static void UpsertTarget(List<VerifyReport.TargetResult> results, VerifyReport.TargetResult fresh)
        {
            if (results == null || fresh == null) return;
            int at = results.FindIndex(r => r != null &&
                ((!string.IsNullOrEmpty(fresh.Name) && string.Equals(r.Name, fresh.Name, StringComparison.OrdinalIgnoreCase)) ||
                 (fresh.Port > 0 && r.Port == fresh.Port)));
            if (at >= 0) results[at] = fresh;
            else results.Add(fresh);
        }
    }

    // MessageBox 会运行嵌套消息循环。退出确认期间暂存唯一在途操作的结果，取消退出时再交付。
    internal sealed class TrayExitConfirmation
    {
        private bool _confirming;
        private MethodInvoker _pending;

        internal bool StoppingForExit { get; private set; }

        internal bool TryBeginStop(Func<bool> prompt, Action stop)
        {
            if (StoppingForExit || !Confirm(prompt)) return false;
            StoppingForExit = true;
            stop();
            return true;
        }

        internal void CancelStop()
        {
            StoppingForExit = false;
        }

        internal bool ConfirmDiscard(Func<bool> prompt, Func<bool> busyPrompt = null)
        {
            // 菜单展开后操作可能已结束，忙时退出提示本身已包含丢弃草稿的确认。
            if (busyPrompt != null) return Confirm(busyPrompt);
            return StoppingForExit || Confirm(prompt);
        }

        internal void Complete(MethodInvoker finish)
        {
            if (_confirming) _pending = finish;
            else finish();
        }

        internal bool Confirm(Func<bool> prompt, bool exitOnYes = true)
        {
            if (_confirming) return false;
            _confirming = true;
            bool exit = false;
            try { exit = prompt(); }
            finally
            {
                _confirming = false;
                MethodInvoker finish = _pending;
                _pending = null;
                if ((!exitOnYes || !exit) && finish != null) finish();
            }
            return exit;
        }
    }

    internal sealed class TrayApplicationContext : ApplicationContext
    {
        private readonly NotifyIcon _tray;
        private readonly Icon _activeIcon;
        private readonly Icon _stoppedIcon;
        private readonly ContextMenuStrip _menu;
        private readonly Font _menuFont;
        private readonly Font _menuBoldFont;
        private bool _trayIconActive = true;
        private bool _wasServiceRunning;
        private bool _unexpectedStopLatched;
        private int _consecutiveStoppedPolls;
        private int _serviceOpDepth;
        private int _elevatedOpBusy;
        private readonly TrayExitConfirmation _exitConfirmation = new TrayExitConfirmation();
        private long _expectedStopDeadlineTicks;
        private readonly System.Windows.Forms.Timer _pollTimer;
        private readonly ToolStripMenuItem _statusItem;
        private readonly ToolStripMenuItem _shellMenu;
        private readonly ToolStripMenuItem _reloadItem;
        private readonly ToolStripMenuItem _stopItem;
        private readonly object _ipcSync = new object();
        private EventWaitHandle _showEvent;
        private EventWaitHandle _stopNoticeEvent;
        private readonly Thread _ipcThread;
        private volatile bool _disposing;
        private ConfigForm _configForm;
        private string _lastEndpoint = "127.0.0.1:3066";
        private bool _configStale;
        private int _pidBeforeServiceOp;
        private int _missingTrackingPolls;
        private bool _trackingLost;

        internal bool TrackingLost { get { return _trackingLost; } }

        public TrayApplicationContext(bool openNow, string showEventName, string stopNoticeEventName)
        {
            _activeIcon = CreateBadgeIcon(true);
            _stoppedIcon = CreateBadgeIcon(false);
            bool initialRunning = Program.IsServiceRunning();
            _trayIconActive = initialRunning;
            _wasServiceRunning = initialRunning;

            _menu = new ContextMenuStrip();
            _menuFont = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            _menuBoldFont = new Font(_menuFont, FontStyle.Bold);
            _menu.Font = _menuFont;
            _menu.ShowImageMargin = false;
            _menu.Padding = new Padding(4, 5, 4, 5);

            _statusItem = new ToolStripMenuItem();
            _statusItem.Enabled = false;
            _statusItem.Padding = new Padding(4, 3, 4, 3);
            _menu.Items.Add(_statusItem);
            _menu.Items.Add(new ToolStripSeparator());

            ToolStripMenuItem editItem = new ToolStripMenuItem("配置代理出口与规则...", null, OnOpenConfig);
            editItem.Font = _menuBoldFont;
            editItem.Padding = new Padding(4, 4, 4, 4);
            _menu.Items.Add(editItem);

            _shellMenu = new ToolStripMenuItem("打开透明代理终端 (xq_wintun shell)");
            _shellMenu.Padding = new Padding(4, 4, 4, 4);
            RebuildShellSubmenu();
            _menu.Items.Add(_shellMenu);
            _reloadItem = new ToolStripMenuItem("刷新重加载配置 (Restart Service)", null, OnReloadService);
            _reloadItem.Padding = new Padding(4, 4, 4, 4);
            _menu.Items.Add(_reloadItem);
            ToolStripMenuItem uiItem = new ToolStripMenuItem("官方可视化管理器 (ProxiFyreUI)...", null, OnOpenOfficialUi);
            uiItem.Padding = new Padding(4, 4, 4, 4);
            _menu.Items.Add(uiItem);
            _menu.Items.Add(new ToolStripSeparator());
            _stopItem = new ToolStripMenuItem("关闭 xq_wintun (停止服务)", null, OnStopServiceAndExit);
            _stopItem.Padding = new Padding(4, 4, 4, 4);
            _menu.Items.Add(_stopItem);
            var exitWhileBusy = new ToolStripMenuItem("仅退出托盘（管理员操作仍会继续）", null, OnExitWhileBusy);
            exitWhileBusy.Padding = _stopItem.Padding;
            _menu.Items.Add(exitWhileBusy);

            ApplyMenuTheme(_menu);
            _menu.Opening += delegate
            {
                bool svcUp = Program.IsServiceRunning();
                bool opBusy = IsElevatedOpBusy();
                _reloadItem.Text = svcUp ? "刷新重加载配置 (Restart Service)" : "重新启动服务 (Start Service)";
                _stopItem.Text = svcUp ? "关闭 xq_wintun (停止服务)" : "退出托盘";
                _reloadItem.Enabled = !opBusy;
                exitWhileBusy.Visible = opBusy;
                _stopItem.Visible = !opBusy;
                _stopItem.Enabled = !opBusy;
                _shellMenu.Enabled = !opBusy;
                RebuildShellSubmenu();
                RefreshCurrentEndpoint();
                ApplyMenuTheme(_menu);
            };

            _tray = new NotifyIcon();
            _tray.Icon = _trayIconActive ? _activeIcon : _stoppedIcon;
            _tray.ContextMenuStrip = _menu;
            _tray.Visible = true;
            _tray.DoubleClick += OnOpenConfig;
            RefreshCurrentEndpoint();

            // WaitShowSignalLoop 借菜单句柄切回界面线程；该句柄默认到首次右键弹出菜单才创建，这里提前创建
            IntPtr menuHandle = _menu.Handle;

            _showEvent = new EventWaitHandle(false, EventResetMode.AutoReset, showEventName);
            _stopNoticeEvent = new EventWaitHandle(false, EventResetMode.AutoReset, stopNoticeEventName);
            _ipcThread = new Thread(WaitShowSignalLoop);
            _ipcThread.IsBackground = true;
            _ipcThread.Start();

            _pollTimer = new System.Windows.Forms.Timer();
            _pollTimer.Interval = 2000;
            _pollTimer.Tick += OnPollTick;
            _pollTimer.Start();

            if (openNow)
            {
                ShowConfigDialog();
            }
        }

        internal bool IsElevatedOpBusy()
        {
            return Thread.VolatileRead(ref _elevatedOpBusy) != 0;
        }

        internal bool TryAcquireElevatedOp()
        {
            return Interlocked.CompareExchange(ref _elevatedOpBusy, 1, 0) == 0;
        }

        internal void ReleaseElevatedOp()
        {
            Interlocked.Exchange(ref _elevatedOpBusy, 0);
        }

        internal void PostElevatedCompletion(MethodInvoker finish)
        {
            if (_disposing) return;
            try
            {
                _menu.BeginInvoke(new MethodInvoker(delegate
                {
                    if (!_disposing) _exitConfirmation.Complete(finish);
                }));
            }
            catch (InvalidOperationException) { ReleaseElevatedOp(); }
        }

        internal void NotifyStillRunning()
        {
            if (_disposing) return;
            try
            {
                _menu.BeginInvoke(new MethodInvoker(delegate
                {
                    if (_disposing || !IsElevatedOpBusy()) return;
                    const string message = "管理员操作已超过 60 秒，仍在等待完成。可从托盘菜单选择仅退出托盘。";
                    if (_configForm != null && !_configForm.IsDisposed) _configForm.ShowWaitStatus(message);
                    _tray.ShowBalloonTip(5000, "xq_wintun", message, ToolTipIcon.Info);
                }));
            }
            catch (InvalidOperationException) { }
        }

        internal void MarkExpectedStop()
        {
            Interlocked.Exchange(ref _expectedStopDeadlineTicks, DateTime.UtcNow.AddSeconds(20).Ticks);
        }

        internal void ClearExpectedStop()
        {
            Interlocked.Exchange(ref _expectedStopDeadlineTicks, 0);
        }

        private bool IsExpectedStopWindow()
        {
            return DateTime.UtcNow.Ticks <= Interlocked.Read(ref _expectedStopDeadlineTicks);
        }

        internal void BeginServiceOperation()
        {
            if (_serviceOpDepth++ == 0)
                ConfigHelper.TryGetServiceProcessId(Program.ServiceName, out _pidBeforeServiceOp);
        }

        internal void EndServiceOperation(bool clearExpectedStopOnRunning = true)
        {
            if (_serviceOpDepth > 0) _serviceOpDepth--;
            ConfigHelper.InvalidateServiceCache();
            bool nowUp = Program.IsServiceRunning();
            if (nowUp)
            {
                if (clearExpectedStopOnRunning) ClearExpectedStop();
                _wasServiceRunning = true;
                _unexpectedStopLatched = false;
                _consecutiveStoppedPolls = 0;
            }
            else
            {
                // 托盘或配置窗自身执行的启停/重载若失败，已由模态框直接报错，此处同步状态避免重复叠弹意外崩溃气泡
                _wasServiceRunning = false;
                _consecutiveStoppedPolls = 0;
                _unexpectedStopLatched = !IsExpectedStopWindow() && ConfigHelper.CountActiveSessionLaunchers() > 0;
            }
            // 服务已停止或换了进程，重新判断跟踪状态。用户取消 UAC 时进程没变，保留原来的结论。
            int pid;
            ConfigHelper.TryGetServiceProcessId(Program.ServiceName, out pid);
            if (pid != _pidBeforeServiceOp)
            {
                _missingTrackingPolls = 0;
                _trackingLost = false;
            }
            RefreshCurrentEndpoint();
        }

        private void WaitShowSignalLoop()
        {
            while (!_disposing)
            {
                try
                {
                    EventWaitHandle showEv;
                    EventWaitHandle stopEv;
                    lock (_ipcSync)
                    {
                        showEv = _showEvent;
                        stopEv = _stopNoticeEvent;
                    }
                    if (showEv == null || stopEv == null) break;
                    int idx = WaitHandle.WaitAny(new WaitHandle[] { showEv, stopEv }, 1000);
                    if (_disposing) break;
                    if (idx == 0)
                    {
                        if (_tray != null && _tray.ContextMenuStrip != null && _tray.ContextMenuStrip.IsHandleCreated)
                        {
                            _tray.ContextMenuStrip.BeginInvoke(new MethodInvoker(ShowConfigDialog));
                        }
                    }
                    else if (idx == 1)
                    {
                        MarkExpectedStop();
                        if (_tray != null && _tray.ContextMenuStrip != null && _tray.ContextMenuStrip.IsHandleCreated)
                        {
                            _tray.ContextMenuStrip.BeginInvoke(new MethodInvoker(OnRemoteStopNotice));
                        }
                    }
                }
                catch { break; }
            }
        }

        private void OnRemoteStopNotice()
        {
            if (_disposing || IsElevatedOpBusy()) return;
            _unexpectedStopLatched = false;
            _consecutiveStoppedPolls = 0;
            if (!Program.IsServiceRunning(includeStarting: true) && (_configForm == null || _configForm.IsDisposed))
            {
                ExitCleanly();
            }
        }

        private static string ClipTooltip(string s)
        {
            if (s == null) return string.Empty;
            return s.Length > 63 ? s.Substring(0, 63) : s;
        }

        private string GetStatusText(bool running)
        {
            if (running)
            {
                if (_trackingLost) return "⚠ xq_wintun: 子进程跟踪已中断 (新子进程会直连)";
                return _configStale
                    ? string.Format("● xq_wintun: 运行中 ({0} · 配置待重载)", _lastEndpoint)
                    : string.Format("● xq_wintun: 运行中 ({0})", _lastEndpoint);
            }
            if (_unexpectedStopLatched)
            {
                int count = ConfigHelper.CountActiveSessionLaunchers();
                return count > 0
                    ? string.Format("⚠ xq_wintun: 服务已意外停止 ({0} 个 TUN 会话未受保护)", count)
                    : "○ xq_wintun: 已停止";
            }
            return "○ xq_wintun: 已停止";
        }

        public void RefreshCurrentEndpoint()
        {
            try
            {
                if (File.Exists(Program.ConfigPath))
                {
                    string json = File.ReadAllText(Program.ConfigPath, Encoding.UTF8);
                    string ep = ConfigHelper.ExtractPrimaryEndpoint(json);
                    if (!string.IsNullOrEmpty(ep))
                        _lastEndpoint = ep;
                }
            }
            catch { }

            bool running = Program.IsServiceRunning();
            _configStale = running && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath);
            if (_statusItem != null)
                _statusItem.Text = GetStatusText(running);
            if (_tray != null)
            {
                bool showActiveIcon = running && !_configStale && !_trackingLost;
                if (showActiveIcon != _trayIconActive)
                {
                    _trayIconActive = showActiveIcon;
                    _tray.Icon = showActiveIcon ? _activeIcon : _stoppedIcon;
                }
                string tip;
                if (running && _trackingLost)
                {
                    tip = "xq_wintun: 子进程跟踪已中断 (新子进程会直连)";
                }
                else if (running)
                {
                    tip = _configStale
                        ? ("xq_wintun: 配置待重载 (" + _lastEndpoint + ")")
                        : ("xq_wintun: 运行中 (" + _lastEndpoint + ")");
                }
                else
                {
                    tip = _unexpectedStopLatched ? "xq_wintun: 服务已意外停止 (TUN 会话未受保护)" : "xq_wintun: 已停止";
                }
                _tray.Text = ClipTooltip(tip);
            }
        }

        private void OnPollTick(object sender, EventArgs e)
        {
            if (_disposing || _serviceOpDepth > 0) return;

            bool running = Program.IsServiceRunning();
            bool runningOrStarting = running || Program.IsServiceRunning(includeStarting: true);
            if (running)
            {
                // 仅在服务从停止状态重新恢复运行时才清除“预期停服”标记；
                // 服务尚未停下（例如用户正在查看 xq_wintun off 弹出的 UAC 对话框的数秒内）绝不提前清零。
                if (ConfigHelper.ShouldClearExpectedStop(_wasServiceRunning, running))
                {
                    ClearExpectedStop();
                }
                _consecutiveStoppedPolls = 0;
            }
            else if (!runningOrStarting)
            {
                if (_consecutiveStoppedPolls < 10) _consecutiveStoppedPolls++;
            }

            int activeLaunchers = (!runningOrStarting) ? ConfigHelper.CountActiveSessionLaunchers() : 0;
            bool nextLatched;
            bool triggerAlert;
            bool holdTray = ConfigHelper.EvaluateUnexpectedStopState(
                _wasServiceRunning,
                runningOrStarting,
                IsExpectedStopWindow(),
                activeLaunchers,
                _consecutiveStoppedPolls,
                _unexpectedStopLatched,
                out nextLatched,
                out triggerAlert);
            _unexpectedStopLatched = nextLatched;
            if (running) _wasServiceRunning = true;
            else if (!holdTray || _unexpectedStopLatched) _wasServiceRunning = false;

            bool trackingAlert = ConfigHelper.EvaluateTrackingState(
                running && ConfigHelper.IsTraceSessionMissing(ConfigHelper.TrackingSessionName),
                ref _missingTrackingPolls,
                ref _trackingLost);

            RefreshCurrentEndpoint();

            if (trackingAlert && _tray != null)
            {
                _tray.ShowBalloonTip(
                    5000,
                    "xq_wintun 子进程跟踪已中断",
                    "服务仍在运行，但新启动的 [TUN] 子进程会直连。请在托盘菜单选择“刷新重加载配置”重启服务，再重开 [TUN] 窗口。",
                    ToolTipIcon.Warning);
            }

            if (triggerAlert && _tray != null)
            {
                _tray.ShowBalloonTip(
                    5000,
                    "xq_wintun 透明代理已中断",
                    string.Format("ProxiFyreService 已意外停止！当前仍有 {0} 个 [TUN] 会话在运行，新连接将不再受透明代理保护。", activeLaunchers),
                    ToolTipIcon.Warning);
            }

            if (_configForm != null && !_configForm.IsDisposed)
            {
                _configForm.UpdateServiceStatusBanner(running, _lastEndpoint, _configStale);
            }

            // 服务停止且既无打开的配置窗、也无意外停服观察/守护时自动收起退出
            if (!runningOrStarting && !holdTray && (_configForm == null || _configForm.IsDisposed))
            {
                ExitCleanly();
            }
        }

        private void OnOpenConfig(object sender, EventArgs e)
        {
            ShowConfigDialog();
        }

        private void ShowConfigDialog()
        {
            if (_disposing || _exitConfirmation.StoppingForExit) return;
            if (_configForm != null && !_configForm.IsDisposed)
            {
                if (_configForm.WindowState == FormWindowState.Minimized)
                    _configForm.WindowState = FormWindowState.Normal;
                _configForm.Show();
                _configForm.BringToFront();
                _configForm.Activate();
                return;
            }

            _configForm = new ConfigForm(this);
            _configForm.FormClosed += (s, args) =>
            {
                _configForm = null;
                if (!Program.IsServiceRunning(includeStarting: true) && !_unexpectedStopLatched && _serviceOpDepth == 0 && !IsElevatedOpBusy())
                    ExitCleanly();
            };
            _configForm.Show();
            _configForm.BringToFront();
            _configForm.Activate();
        }

        private void RebuildShellSubmenu()
        {
            _shellMenu.DropDownItems.Clear();
            RoutesConfig rcfg = null;
            try { rcfg = MihomoApiClient.LoadRoutesConfig(); } catch { }
            string defLabel = "默认 (继承当前时区与语言)";
            if (rcfg != null && !string.IsNullOrEmpty(rcfg.DefaultRoute))
            {
                RouteEntry defEntry = null;
                foreach (RouteEntry re in rcfg.Routes)
                {
                    if (string.Equals(re.Name, rcfg.DefaultRoute, StringComparison.OrdinalIgnoreCase)) { defEntry = re; break; }
                }
                if (defEntry != null)
                {
                    string regPart = string.IsNullOrEmpty(defEntry.Region) ? "" : (" · " + defEntry.Region);
                    defLabel = string.Format("默认 (走路由 {0} · :{1}{2})", defEntry.Name, defEntry.Port, regPart);
                }
            }
            _shellMenu.DropDownItems.Add(new ToolStripMenuItem(defLabel, null, OnOpenShellDefault));
            _shellMenu.DropDownItems.Add(new ToolStripMenuItem("US · 洛杉矶时区 · 英文 (-US)", null, OnOpenShellUS));
            _shellMenu.DropDownItems.Add(new ToolStripMenuItem("SG · 新加坡时区 · 中文 (-SG)", null, OnOpenShellSG));
            try
            {
                if (rcfg == null || rcfg.Routes == null || rcfg.Routes.Count == 0) return;
                string cfgJson = File.Exists(Program.ConfigPath) ? File.ReadAllText(Program.ConfigPath, Encoding.UTF8) : null;
                if (string.IsNullOrEmpty(cfgJson)) return;
                string baseLauncher = Program.GetLauncherPath();
                bool addedSep = false;
                foreach (RouteEntry entry in rcfg.Routes)
                {
                    string ep, slotExe;
                    if (!ConfigHelper.TryFindDedicatedRouteSlot(cfgJson, entry.Port, baseLauncher, out ep, out slotExe))
                        continue;
                    if (!File.Exists(slotExe)) continue;
                    if (!addedSep)
                    {
                        _shellMenu.DropDownItems.Add(new ToolStripSeparator());
                        addedSep = true;
                    }
                    string capturedName = entry.Name;
                    string regHint = string.IsNullOrEmpty(entry.Region) ? "" : (" · " + entry.Region);
                    string modeHint = string.Equals(entry.Mode, "direct", StringComparison.OrdinalIgnoreCase) ? "混合端口" : (entry.Group ?? "Mihomo");
                    string label = string.Format("路由 {0} (:{1} · {2}{3})", entry.Name, entry.Port, modeHint, regHint);
                    _shellMenu.DropDownItems.Add(new ToolStripMenuItem(label, null, delegate { OpenShell("", capturedName); }));
                }
            }
            catch { }
        }

        private void OnOpenShellDefault(object sender, EventArgs e) { OpenShell("", ""); }
        private void OnOpenShellUS(object sender, EventArgs e) { OpenShell("US", ""); }
        private void OnOpenShellSG(object sender, EventArgs e) { OpenShell("SG", ""); }

        internal void OpenShell(string region)
        {
            OpenShell(region, "");
        }

        internal void OpenShell(string region, string routeName)
        {
            string launcher = Program.GetLauncherPath();
            if (!File.Exists(launcher))
            {
                MessageBox.Show("未找到启动壳: " + launcher, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            if (!Program.IsServiceRunning())
            {
                MessageBox.Show("ProxiFyreService 当前未运行，请先开启服务。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            string liveEp;
            string cfgErr;
            if (!ConfigHelper.ValidateLiveLauncherConfig(Program.ConfigPath, launcher, out liveEp, out cfgErr))
            {
                MessageBox.Show("规则配置校验未通过，已拒绝打开代理终端（防止静默直连）:\n" + cfgErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            if (_trackingLost || ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath))
            {
                DialogResult dr = MessageBox.Show(
                    _trackingLost
                        ? "子进程跟踪已中断，新启动的 [TUN] 子进程会直连。\n\n是否立即重启服务后再打开终端？已打开的 [TUN] 窗口也需要重开。"
                        : "检测到 app-config.json 在服务启动后已修改，运行中的服务尚未重载最新配置。\n\n是否立即重启服务重载配置后再打开终端？",
                    _trackingLost ? "xq_wintun 子进程跟踪已中断" : "xq_wintun 配置待重载",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question);
                // 弹窗期间托盘若已退出，系统会自动返回默认的“是”。
                if (dr != DialogResult.Yes || _disposing) return;
                if (!TryAcquireElevatedOp())
                {
                    MessageBox.Show("当前已有管理员操作正在进行中，请等待完成后再打开终端。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    return;
                }
                _reloadItem.Enabled = false;
                _stopItem.Enabled = false;
                _shellMenu.Enabled = false;
                BeginServiceOperation();
                string capRegion = region;
                string capRoute = routeName;
                string capLauncher = launcher;
                ThreadPool.QueueUserWorkItem(delegate
                {
                    string reloadErr = null;
                    bool reloaded = false;
                    try
                    {
                        reloaded = ConfigHelper.RestartServiceElevated(NotifyStillRunning, out reloadErr);
                    }
                    catch (Exception ex)
                    {
                        reloadErr = ex.Message;
                    }
                    MethodInvoker finish = delegate
                    {
                        ReleaseElevatedOp();
                        if (_disposing) return;
                        _reloadItem.Enabled = true;
                        _stopItem.Enabled = true;
                        _shellMenu.Enabled = true;
                        EndServiceOperation();
                        if (_configForm != null && !_configForm.IsDisposed)
                        {
                            _configForm.UpdateServiceStatusBanner(Program.IsServiceRunning(), _lastEndpoint, _configStale);
                        }
                        if (!reloaded)
                        {
                            if (!string.IsNullOrEmpty(reloadErr))
                                MessageBox.Show("重载服务失败，已取消打开终端:\n" + reloadErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                            return;
                        }
                        string freshEp;
                        string freshErr;
                        if (!ConfigHelper.ValidateLiveLauncherConfig(Program.ConfigPath, capLauncher, out freshEp, out freshErr))
                        {
                            MessageBox.Show("规则配置校验未通过，已拒绝打开代理终端（防止静默直连）:\n" + freshErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                            return;
                        }
                        ContinueOpenShell(capRegion, capRoute, capLauncher, freshEp);
                    };
                    PostElevatedCompletion(finish);
                });
                return;
            }

            ContinueOpenShell(region, routeName, launcher, liveEp);
        }

        private void ContinueOpenShell(string region, string routeName, string launcher, string liveEp)
        {
            string targetEp = liveEp;
            string effectiveRoute = routeName;
            string routesPath = MihomoApiClient.GetRoutesFilePath();
            RoutesConfig rcfg = null;
            if (string.IsNullOrEmpty(effectiveRoute) && string.IsNullOrEmpty(region))
            {
                string loadErr;
                if (!MihomoApiClient.TryLoadRoutesConfig(routesPath, out rcfg, out loadErr))
                {
                    MessageBox.Show("路由配置 routes.json 格式或结构损坏，已拒绝打开代理终端（防止走错出口）:\n" + loadErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return;
                }
                if (rcfg != null && !string.IsNullOrEmpty(rcfg.DefaultRoute))
                    effectiveRoute = rcfg.DefaultRoute;
            }
            if (!string.IsNullOrEmpty(effectiveRoute))
            {
                if (rcfg == null)
                {
                    string loadErr;
                    if (!MihomoApiClient.TryLoadRoutesConfig(routesPath, out rcfg, out loadErr))
                    {
                        MessageBox.Show("路由配置 routes.json 格式或结构损坏，已拒绝打开代理终端:\n" + loadErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        return;
                    }
                }
                RouteEntry matched = null;
                foreach (RouteEntry re in rcfg.Routes)
                {
                    if (string.Equals(re.Name, effectiveRoute, StringComparison.OrdinalIgnoreCase))
                    {
                        matched = re;
                        break;
                    }
                }
                if (matched == null)
                {
                    MessageBox.Show("未在 routes.json 中找到路由别名: " + effectiveRoute, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return;
                }
                string cfgJson = File.ReadAllText(Program.ConfigPath, Encoding.UTF8);
                string slotEp, slotExe;
                if (!ConfigHelper.TryFindRouteLauncher(cfgJson, matched.Port, launcher, out slotEp, out slotExe) || !File.Exists(slotExe))
                {
                    MessageBox.Show("路由槽位 " + matched.Name + " (:" + matched.Port + ") 尚未同步到 ProxiFyre。\n请在「多路路由」页点击“同步槽位到 ProxiFyre”，或执行 xq_wintun route sync-pf。",
                        "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
                targetEp = slotEp;
                routeName = matched.Name;
            }

            string host;
            int port;
            if (!ConfigHelper.TrySplitEndpoint(targetEp, out host, out port))
            {
                MessageBox.Show("规则中的代理地址格式无效: " + targetEp, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            ProbeResult up = ConfigHelper.ProbeForShell(host, port);
            if (!up.Socks5Tcp || !up.UdpAssociate)
            {
                MessageBox.Show(
                    string.Format("上游代理 {0} 握手未通过 ({1})，已拒绝打开代理终端。", targetEp, up.Error ?? "SOCKS5 TCP/UDP 不可用"),
                    "xq_wintun",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return;
            }

            string pwsh = Program.FindPwsh();
            if (pwsh == null)
            {
                MessageBox.Show("未找到 PowerShell 7 (pwsh.exe)，无法打开代理终端。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            string script = Program.GetControlScriptPath();
            if (!File.Exists(script))
            {
                MessageBox.Show("未找到控制脚本: " + script + "\n请重新运行 install.ps1，或从仓库复制 xq_wintun.ps1 后重试。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            if (!Program.IsControlScriptCompatible(script))
            {
                MessageBox.Show("控制脚本与托盘版本不匹配: " + script + "\n请重新运行 install.ps1，或从仓库复制最新的 xq_wintun.ps1 后重试。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            try
            {
                _lastEndpoint = liveEp;
                RefreshCurrentEndpoint();
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pwsh;
                psi.Arguments = Program.BuildShellArguments(script, region, routeName);
                psi.UseShellExecute = false;
                Program.PrepareShellEnvironment(psi.EnvironmentVariables);
                // 上游探测期间服务可能重启，启动终端前再次读取实际状态。
                if (!Program.IsServiceRunning())
                {
                    MessageBox.Show("ProxiFyreService 尚未就绪，已取消启动终端。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show("启动代理终端失败: " + ex.Message, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void OnReloadService(object sender, EventArgs e)
        {
            if (_disposing || !TryAcquireElevatedOp()) return;
            bool wasUp = Program.IsServiceRunning();
            _reloadItem.Enabled = false;
            _stopItem.Enabled = false;
            _shellMenu.Enabled = false;
            BeginServiceOperation();
            ThreadPool.QueueUserWorkItem(delegate
            {
                string err = null;
                bool ok = false;
                try
                {
                    ok = wasUp
                        ? ConfigHelper.RestartServiceElevated(NotifyStillRunning, out err)
                        : ConfigHelper.StartServiceElevated(NotifyStillRunning, out err);
                }
                catch (Exception ex)
                {
                    err = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    ReleaseElevatedOp();
                    if (_disposing) return;
                    _reloadItem.Enabled = true;
                    _stopItem.Enabled = true;
                    _shellMenu.Enabled = true;
                    EndServiceOperation();
                    if (ok)
                    {
                        if (_configForm != null && !_configForm.IsDisposed)
                        {
                            _configForm.UpdateServiceStatusBanner(Program.IsServiceRunning(), _lastEndpoint, _configStale);
                        }
                        if (_tray != null)
                        {
                            _tray.ShowBalloonTip(2000, "xq_wintun",
                                (wasUp ? "ProxiFyreService 已刷新重载 (" : "ProxiFyreService 已重新启动 (") + _lastEndpoint + ")",
                                ToolTipIcon.Info);
                        }
                    }
                    else if (!string.IsNullOrEmpty(err))
                    {
                        if (_configForm != null && !_configForm.IsDisposed)
                        {
                            _configForm.UpdateServiceStatusBanner(Program.IsServiceRunning(), _lastEndpoint, _configStale);
                        }
                        MessageBox.Show((wasUp ? "刷新重载" : "启动") + "服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                };
                PostElevatedCompletion(finish);
            });
        }

        private void OnOpenOfficialUi(object sender, EventArgs e)
        {
            if (!File.Exists(Program.OfficialUiPath))
            {
                MessageBox.Show("未找到 ProxiFyreUI.exe: " + Program.OfficialUiPath, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(Program.OfficialUiPath);
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show("无法启动 ProxiFyreUI: " + ex.Message, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void OnExitWhileBusy(object sender, EventArgs e)
        {
            ExitCleanly(delegate
            {
                return MessageBox.Show("退出将丢弃未保存的草稿，已发起的管理员操作仍可能继续。确认退出托盘？",
                    "xq_wintun", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2)
                    == DialogResult.Yes;
            });
        }

        private void OnStopServiceAndExit(object sender, EventArgs e)
        {
            if (_disposing || !TryAcquireElevatedOp()) return;
            if (!Program.IsServiceRunning(includeStarting: true))
            {
                ReleaseElevatedOp();
                ExitCleanly();
                return;
            }
            if (!_exitConfirmation.TryBeginStop(ConfirmDraftDiscard, StopServiceAndExit))
                ReleaseElevatedOp();
        }

        private void StopServiceAndExit()
        {
            // 确认草稿期间，终端可能已通过 xq_wintun off 停服。
            if (!Program.IsServiceRunning(includeStarting: true))
            {
                ReleaseElevatedOp();
                ExitCleanly();
                return;
            }
            // 确认后到停服完成前禁止新增草稿，取消授权或停服失败时恢复编辑。
            if (_configForm != null && !_configForm.IsDisposed) _configForm.Enabled = false;
            MarkExpectedStop();
            _reloadItem.Enabled = false;
            _stopItem.Enabled = false;
            _shellMenu.Enabled = false;
            BeginServiceOperation();
            ThreadPool.QueueUserWorkItem(delegate
            {
                string err = null;
                bool stopped = false;
                try
                {
                    stopped = ConfigHelper.StopServiceElevated(NotifyStillRunning, out err);
                }
                catch (Exception ex)
                {
                    err = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    ReleaseElevatedOp();
                    if (_disposing) return;
                    _reloadItem.Enabled = true;
                    _stopItem.Enabled = true;
                    _shellMenu.Enabled = true;
                    EndServiceOperation(clearExpectedStopOnRunning: !stopped);
                    if (stopped)
                    {
                        ExitCleanly();
                    }
                    else
                    {
                        _exitConfirmation.CancelStop();
                        if (_configForm != null && !_configForm.IsDisposed) _configForm.Enabled = true;
                        if (!string.IsNullOrEmpty(err))
                            MessageBox.Show("停止服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                };
                PostElevatedCompletion(finish);
            });
        }

        private void CloseIpcEvents()
        {
            lock (_ipcSync)
            {
                if (_showEvent != null)
                {
                    try { _showEvent.Dispose(); } catch { }
                    _showEvent = null;
                }
                if (_stopNoticeEvent != null)
                {
                    try { _stopNoticeEvent.Dispose(); } catch { }
                    _stopNoticeEvent = null;
                }
            }
        }

        internal bool ConfirmFormDiscard(Func<bool> prompt)
        {
            return _exitConfirmation.Confirm(prompt, exitOnYes: false);
        }

        private bool ConfirmDraftDiscard()
        {
            return _configForm == null || _configForm.IsDisposed || _configForm.PromptDiscard("退出托盘");
        }

        private void ExitCleanly(Func<bool> busyPrompt = null)
        {
            if (_disposing) return;
            if (!_exitConfirmation.ConfirmDiscard(ConfirmDraftDiscard, busyPrompt)) return;
            _disposing = true;
            if (_configForm != null) _configForm.Dispose();
            _configForm = null;
            // 立即释放命名唤醒事件句柄，防止退出排空期间外部 xq_wintun ui 误以为已唤醒成功而丢失开窗请求
            CloseIpcEvents();
            if (_pollTimer != null) _pollTimer.Stop();
            if (_tray != null) _tray.Visible = false;
            ExitThread();
        }

        protected override void Dispose(bool disposing)
        {
            _disposing = true;
            if (disposing)
            {
                CloseIpcEvents();
                if (_pollTimer != null) _pollTimer.Dispose();
                if (_tray != null)
                {
                    _tray.Visible = false;
                    _tray.Dispose();
                }
                if (_menu != null) _menu.Dispose();
                if (_menuBoldFont != null) _menuBoldFont.Dispose();
                if (_menuFont != null) _menuFont.Dispose();
                if (_activeIcon != null) _activeIcon.Dispose();
                if (_stoppedIcon != null) _stoppedIcon.Dispose();
            }
            base.Dispose(disposing);
        }

        private static void ApplyMenuTheme(ContextMenuStrip menu)
        {
            UiTheme theme = UiTheme.Detect();
            menu.BackColor = theme.Card;
            menu.ForeColor = theme.TextPrimary;
            menu.Renderer = new FluentMenuRenderer(theme);
            foreach (ToolStripItem item in menu.Items)
            {
                item.ForeColor = item.Enabled ? theme.TextPrimary : theme.TextMuted;
                ToolStripMenuItem parent = item as ToolStripMenuItem;
                if (parent != null && parent.HasDropDownItems)
                {
                    parent.DropDown.BackColor = theme.Card;
                    parent.DropDown.ForeColor = theme.TextPrimary;
                    parent.DropDown.Renderer = menu.Renderer;
                    foreach (ToolStripItem sub in parent.DropDownItems)
                        sub.ForeColor = theme.TextPrimary;
                }
            }
        }

        public static Icon CreateBadgeIcon(bool active = true)
        {
            using (Bitmap bmp = new Bitmap(32, 32))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    GdiHelper.DrawBrandBadge(g, new RectangleF(1f, 1f, 30f, 30f), 8f, active);
                }
                IntPtr hIcon = bmp.GetHicon();
                try
                {
                    // Clone() 生成由 Icon 自身托管生命周期的副本，Dispose() 时自动释放底层 HICON。
                    using (Icon borrowed = Icon.FromHandle(hIcon))
                    {
                        return (Icon)borrowed.Clone();
                    }
                }
                finally
                {
                    try { NativeMethods.DestroyIcon(hIcon); } catch { }
                }
            }
        }
    }

    // Win11 Fluent 浅色 / 深色主题与原生窗口外观
    internal sealed class UiTheme
    {
        public bool IsDark;
        public Color SidebarBg;
        public Color CanvasBg;
        public Color Card;
        public Color CardSubtle;
        public Color FooterBg;
        public Color Border;
        public Color BorderStrong;
        public Color TextPrimary;
        public Color TextSecondary;
        public Color TextMuted;
        public Color Accent;
        public Color AccentHover;
        public Color AccentPress;
        public Color AccentText;
        public Color AccentSoft;
        public Color NavHover;
        public Color NavSelected;
        public Color InputBg;
        public Color InputBorder;
        public Color CodeBg;
        public Color SuccessBg;
        public Color SuccessFg;
        public Color WarningBg;
        public Color WarningFg;
        public Color DangerBg;
        public Color DangerFg;
        public Color DangerBorder;
        public Color ListHover;
        public Color ListSelected;
        public Color ListHeaderBg;
        public Color PillBg;
        public Color PillFg;

        public static bool IsSystemDarkMode()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
                {
                    if (key != null)
                    {
                        object val = key.GetValue("AppsUseLightTheme");
                        if (val is int) return ((int)val) == 0;
                    }
                }
            }
            catch { }
            return false;
        }

        public static UiTheme Detect()
        {
            return IsSystemDarkMode() ? CreateDark() : CreateLight();
        }

        public static UiTheme CreateLight()
        {
            UiTheme t = new UiTheme();
            t.IsDark = false;
            t.SidebarBg = Color.FromArgb(238, 242, 246);
            t.CanvasBg = Color.FromArgb(245, 247, 250);
            t.Card = Color.FromArgb(255, 255, 255);
            t.CardSubtle = Color.FromArgb(248, 250, 252);
            t.FooterBg = Color.FromArgb(252, 253, 255);
            t.Border = Color.FromArgb(226, 232, 240);
            t.BorderStrong = Color.FromArgb(203, 213, 225);
            t.TextPrimary = Color.FromArgb(15, 23, 42);
            t.TextSecondary = Color.FromArgb(71, 85, 105);
            t.TextMuted = Color.FromArgb(120, 134, 152);
            t.Accent = Color.FromArgb(0, 103, 192);
            t.AccentHover = Color.FromArgb(0, 90, 170);
            t.AccentPress = Color.FromArgb(0, 76, 145);
            t.AccentText = Color.White;
            t.AccentSoft = Color.FromArgb(230, 243, 255);
            t.NavHover = Color.FromArgb(228, 234, 241);
            t.NavSelected = Color.FromArgb(255, 255, 255);
            t.InputBg = Color.FromArgb(255, 255, 255);
            t.InputBorder = Color.FromArgb(203, 213, 225);
            t.CodeBg = Color.FromArgb(248, 250, 252);
            t.SuccessBg = Color.FromArgb(220, 252, 231);
            t.SuccessFg = Color.FromArgb(21, 128, 61);
            t.WarningBg = Color.FromArgb(254, 243, 199);
            t.WarningFg = Color.FromArgb(180, 83, 9);
            t.DangerBg = Color.FromArgb(254, 226, 226);
            t.DangerFg = Color.FromArgb(185, 28, 28);
            t.DangerBorder = Color.FromArgb(248, 180, 180);
            t.ListHover = Color.FromArgb(241, 245, 249);
            t.ListSelected = Color.FromArgb(224, 240, 255);
            t.ListHeaderBg = Color.FromArgb(248, 250, 252);
            t.PillBg = Color.FromArgb(238, 242, 246);
            t.PillFg = Color.FromArgb(71, 85, 105);
            return t;
        }

        public static UiTheme CreateDark()
        {
            UiTheme t = new UiTheme();
            t.IsDark = true;
            t.SidebarBg = Color.FromArgb(24, 27, 32);
            t.CanvasBg = Color.FromArgb(30, 34, 40);
            t.Card = Color.FromArgb(38, 43, 51);
            t.CardSubtle = Color.FromArgb(33, 38, 45);
            t.FooterBg = Color.FromArgb(27, 31, 37);
            t.Border = Color.FromArgb(54, 61, 72);
            t.BorderStrong = Color.FromArgb(74, 83, 98);
            t.TextPrimary = Color.FromArgb(241, 245, 249);
            t.TextSecondary = Color.FromArgb(176, 188, 204);
            t.TextMuted = Color.FromArgb(128, 141, 158);
            t.Accent = Color.FromArgb(76, 194, 255);
            t.AccentHover = Color.FromArgb(105, 206, 255);
            t.AccentPress = Color.FromArgb(56, 174, 236);
            t.AccentText = Color.FromArgb(15, 23, 34);
            t.AccentSoft = Color.FromArgb(30, 58, 78);
            t.NavHover = Color.FromArgb(36, 41, 49);
            t.NavSelected = Color.FromArgb(44, 50, 60);
            t.InputBg = Color.FromArgb(28, 32, 38);
            t.InputBorder = Color.FromArgb(66, 75, 88);
            t.CodeBg = Color.FromArgb(24, 28, 34);
            t.SuccessBg = Color.FromArgb(22, 54, 38);
            t.SuccessFg = Color.FromArgb(74, 222, 128);
            t.WarningBg = Color.FromArgb(66, 46, 18);
            t.WarningFg = Color.FromArgb(251, 191, 36);
            t.DangerBg = Color.FromArgb(68, 28, 32);
            t.DangerFg = Color.FromArgb(248, 113, 113);
            t.DangerBorder = Color.FromArgb(120, 48, 54);
            t.ListHover = Color.FromArgb(46, 52, 62);
            t.ListSelected = Color.FromArgb(34, 62, 86);
            t.ListHeaderBg = Color.FromArgb(33, 38, 45);
            t.PillBg = Color.FromArgb(52, 59, 70);
            t.PillFg = Color.FromArgb(203, 213, 225);
            return t;
        }

        public static void ApplyWindowChrome(Form form, UiTheme theme)
        {
            if (form == null || !form.IsHandleCreated) return;
            try
            {
                int dark = theme.IsDark ? 1 : 0;
                NativeMethods.DwmSetWindowAttribute(form.Handle, NativeMethods.DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, Marshal.SizeOf(typeof(int)));
                int corner = NativeMethods.DWMWCP_ROUND;
                NativeMethods.DwmSetWindowAttribute(form.Handle, NativeMethods.DWMWA_WINDOW_CORNER_PREFERENCE, ref corner, Marshal.SizeOf(typeof(int)));
                int captionColor = ColorToColorRef(theme.SidebarBg);
                NativeMethods.DwmSetWindowAttribute(form.Handle, NativeMethods.DWMWA_CAPTION_COLOR, ref captionColor, Marshal.SizeOf(typeof(int)));
                int textColor = ColorToColorRef(theme.TextPrimary);
                NativeMethods.DwmSetWindowAttribute(form.Handle, NativeMethods.DWMWA_TEXT_COLOR, ref textColor, Marshal.SizeOf(typeof(int)));
            }
            catch { }
        }

        public static void ApplyScrollTheme(Control control, UiTheme theme)
        {
            if (control == null || !control.IsHandleCreated) return;
            try
            {
                NativeMethods.SetWindowTheme(control.Handle, theme.IsDark ? "DarkMode_Explorer" : "Explorer", null);
            }
            catch { }
        }

        private static int ColorToColorRef(Color c)
        {
            return c.R | (c.G << 8) | (c.B << 16);
        }
    }

    internal static class GdiHelper
    {
        public static GraphicsPath CreateRoundRect(RectangleF rect, float radius)
        {
            GraphicsPath path = new GraphicsPath();
            float r = Math.Min(radius, Math.Min(rect.Width, rect.Height) / 2f);
            if (r <= 0.5f)
            {
                path.AddRectangle(rect);
                return path;
            }
            float d = r * 2f;
            path.AddArc(rect.X, rect.Y, d, d, 180, 90);
            path.AddArc(rect.Right - d, rect.Y, d, d, 270, 90);
            path.AddArc(rect.Right - d, rect.Bottom - d, d, d, 0, 90);
            path.AddArc(rect.X, rect.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        public static Font CreateCodeFont(float size)
        {
            string[] preferred = new[] { "Cascadia Mono", "Cascadia Code", "Consolas" };
            foreach (string name in preferred)
            {
                try
                {
                    using (Font probe = new Font(name, size, FontStyle.Regular))
                    {
                        if (string.Equals(probe.Name, name, StringComparison.OrdinalIgnoreCase))
                            return new Font(name, size, FontStyle.Regular);
                    }
                }
                catch { }
            }
            return new Font(FontFamily.GenericMonospace, size, FontStyle.Regular);
        }

        public static void DrawBrandBadge(Graphics g, RectangleF rect, float radius, bool active = true)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            Color c1 = active ? Color.FromArgb(15, 118, 110) : Color.FromArgb(71, 85, 105);
            Color c2 = active ? Color.FromArgb(13, 148, 136) : Color.FromArgb(100, 116, 139);
            Color bd = active ? Color.FromArgb(94, 234, 212) : Color.FromArgb(251, 191, 36);
            using (GraphicsPath path = CreateRoundRect(rect, radius))
            using (LinearGradientBrush bg = new LinearGradientBrush(rect, c1, c2, LinearGradientMode.ForwardDiagonal))
            using (Pen border = new Pen(bd, Math.Max(1.2f, rect.Width * 0.05f)))
            {
                g.FillPath(bg, path);
                g.DrawPath(border, path);
            }

            float fontSize = rect.Width * 0.40f;
            using (Font f = new Font("Segoe UI", fontSize, FontStyle.Bold, GraphicsUnit.Pixel))
            using (SolidBrush fg = new SolidBrush(Color.White))
            using (StringFormat sf = new StringFormat())
            {
                sf.Alignment = StringAlignment.Center;
                sf.LineAlignment = StringAlignment.Center;
                RectangleF textRect = new RectangleF(rect.X, rect.Y + rect.Height * 0.03f, rect.Width, rect.Height);
                g.DrawString("XQ", f, fg, textRect, sf);
            }
        }

        public static float GetDpiScale(Control control)
        {
            try
            {
                using (Graphics g = control.CreateGraphics())
                    return Math.Max(1.0f, g.DpiX / 96.0f);
            }
            catch
            {
                return 1.0f;
            }
        }

        public static int Scale(Control control, int px)
        {
            return (int)Math.Round(px * GetDpiScale(control));
        }

        public static float ScaleF(Control control, float px)
        {
            return px * GetDpiScale(control);
        }
    }

    // 集中缓存窗体与自绘控件使用的字体，统一释放，避免在 OnPaint 中反复分配 Font 句柄。
    internal sealed class UiFonts : IDisposable
    {
        public readonly Font Title;
        public readonly Font Brand;
        public readonly Font CardTitle;
        public readonly Font MetricValue;
        public readonly Font Nav;
        public readonly Font NavBold;
        public readonly Font Body;
        public readonly Font BodyBold;
        public readonly Font Small;
        public readonly Font SmallBold;
        public readonly Font Caption;
        public readonly Font Badge;
        public readonly Font Code;

        public UiFonts()
        {
            Title = new Font("Microsoft YaHei UI", 14F, FontStyle.Bold);
            Brand = new Font("Microsoft YaHei UI", 12F, FontStyle.Bold);
            CardTitle = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold);
            MetricValue = new Font("Microsoft YaHei UI", 10.2F, FontStyle.Bold);
            Nav = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            NavBold = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold);
            Body = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);
            BodyBold = new Font("Microsoft YaHei UI", 9F, FontStyle.Bold);
            Small = new Font("Microsoft YaHei UI", 8.5F, FontStyle.Regular);
            SmallBold = new Font("Microsoft YaHei UI", 8.5F, FontStyle.Bold);
            Caption = new Font("Microsoft YaHei UI", 8.2F, FontStyle.Regular);
            Badge = new Font("Microsoft YaHei UI", 7.8F, FontStyle.Bold);
            Code = GdiHelper.CreateCodeFont(10F);
        }

        public void Dispose()
        {
            Title.Dispose();
            Brand.Dispose();
            CardTitle.Dispose();
            MetricValue.Dispose();
            Nav.Dispose();
            NavBold.Dispose();
            Body.Dispose();
            BodyBold.Dispose();
            Small.Dispose();
            SmallBold.Dispose();
            Caption.Dispose();
            Badge.Dispose();
            Code.Dispose();
        }
    }

    internal enum ButtonVariant
    {
        Primary,
        Secondary,
        Subtle,
        Danger,
        Chip,
        ChipActive
    }

    internal sealed class FluentButton : Control
    {
        private UiTheme _theme;
        private ButtonVariant _variant = ButtonVariant.Secondary;
        private Font _ownedFont;
        private bool _hover;
        private bool _pressed;
        private int _cornerRadius = 6;

        public ButtonVariant Variant
        {
            get { return _variant; }
            set { if (_variant == value) return; _variant = value; Invalidate(); }
        }

        public int CornerRadius
        {
            get { return _cornerRadius; }
            set { if (_cornerRadius == value) return; _cornerRadius = value; Invalidate(); }
        }

        public FluentButton(string text, ButtonVariant variant, UiTheme theme, UiFonts fonts = null)
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.Selectable | ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            Text = text;
            _variant = variant;
            _theme = theme;
            Cursor = Cursors.Hand;
            Padding = new Padding(14, 6, 14, 6);
            if (fonts != null)
            {
                Font = variant == ButtonVariant.Primary ? fonts.BodyBold : fonts.Body;
            }
            else
            {
                _ownedFont = new Font("Microsoft YaHei UI", 9F, variant == ButtonVariant.Primary ? FontStyle.Bold : FontStyle.Regular);
                Font = _ownedFont;
            }
            AutoSize = false;
            Height = 34;
            UpdatePreferredWidth();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && _ownedFont != null)
            {
                _ownedFont.Dispose();
                _ownedFont = null;
            }
            base.Dispose(disposing);
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            Invalidate();
        }

        public void UpdatePreferredWidth()
        {
            Size sz = TextRenderer.MeasureText(Text ?? string.Empty, Font);
            Width = Math.Max(68, sz.Width + Padding.Horizontal + 6);
        }

        protected override void OnTextChanged(EventArgs e)
        {
            base.OnTextChanged(e);
            UpdatePreferredWidth();
            Invalidate();
        }

        protected override void OnMouseEnter(EventArgs e) { base.OnMouseEnter(e); _hover = true; Invalidate(); }
        protected override void OnMouseLeave(EventArgs e) { base.OnMouseLeave(e); _hover = false; _pressed = false; Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs e) { base.OnMouseDown(e); if (e.Button == MouseButtons.Left) { _pressed = true; Focus(); Invalidate(); } }
        protected override void OnMouseUp(MouseEventArgs e) { base.OnMouseUp(e); _pressed = false; Invalidate(); }
        protected override void OnGotFocus(EventArgs e) { base.OnGotFocus(e); Invalidate(); }
        protected override void OnLostFocus(EventArgs e) { base.OnLostFocus(e); Invalidate(); }
        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Space || e.KeyCode == Keys.Enter)
            {
                OnClick(EventArgs.Empty);
                e.Handled = true;
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            Color bg;
            Color fg;
            Color border = Color.Transparent;

            if (!Enabled)
            {
                bg = _variant == ButtonVariant.Subtle ? Color.Transparent : _theme.CardSubtle;
                fg = _theme.TextMuted;
                border = _variant == ButtonVariant.Subtle ? Color.Transparent : _theme.Border;
            }
            else if (_variant == ButtonVariant.Primary)
            {
                bg = _pressed ? _theme.AccentPress : (_hover ? _theme.AccentHover : _theme.Accent);
                fg = _theme.AccentText;
            }
            else if (_variant == ButtonVariant.Danger)
            {
                bg = _pressed ? _theme.DangerBorder : (_hover ? _theme.DangerBg : _theme.Card);
                fg = _theme.DangerFg;
                border = _theme.DangerBorder;
            }
            else if (_variant == ButtonVariant.Subtle)
            {
                bg = _pressed ? _theme.Border : (_hover ? _theme.NavHover : Color.Transparent);
                fg = _theme.TextSecondary;
            }
            else if (_variant == ButtonVariant.ChipActive)
            {
                bg = _theme.AccentSoft;
                fg = _theme.Accent;
                border = _theme.Accent;
            }
            else if (_variant == ButtonVariant.Chip)
            {
                bg = _pressed ? _theme.Border : (_hover ? _theme.NavHover : _theme.CardSubtle);
                fg = _theme.TextSecondary;
                border = _hover ? _theme.BorderStrong : _theme.Border;
            }
            else
            {
                bg = _pressed ? _theme.Border : (_hover ? _theme.ListHover : _theme.Card);
                fg = _theme.TextPrimary;
                border = _hover ? _theme.BorderStrong : _theme.Border;
            }

            float s = GdiHelper.GetDpiScale(this);
            float r = _cornerRadius * s;
            RectangleF rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, r))
            {
                if (bg != Color.Transparent)
                {
                    using (SolidBrush br = new SolidBrush(bg)) g.FillPath(br, path);
                }
                if (border != Color.Transparent)
                {
                    using (Pen p = new Pen(border, 1f)) g.DrawPath(p, path);
                }
                if (Focused && Enabled)
                {
                    RectangleF focusRect = new RectangleF(1.5f, 1.5f, Width - 3.5f, Height - 3.5f);
                    using (GraphicsPath fp = GdiHelper.CreateRoundRect(focusRect, Math.Max(2f, r - 1f)))
                    using (Pen p = new Pen(_theme.Accent, 1.2f))
                        g.DrawPath(p, fp);
                }
            }

            TextRenderer.DrawText(g, Text, Font, ClientRectangle, fg,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
        }
    }

    internal sealed class DoubleBufferedPanel : Panel
    {
        public DoubleBufferedPanel()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            UpdateStyles();
        }
    }

    internal sealed class CardPanel : Panel
    {
        private UiTheme _theme;
        private int _radius = 10;
        private bool _useSubtleBg;

        public CardPanel(UiTheme theme, bool subtleBg = false, int radius = 10)
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            _theme = theme;
            _useSubtleBg = subtleBg;
            _radius = radius;
            BackColor = subtleBg ? theme.CardSubtle : theme.Card;
            Padding = new Padding(18, 16, 18, 16);
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            BackColor = _useSubtleBg ? theme.CardSubtle : theme.Card;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Color parentBg = Parent != null ? Parent.BackColor : _theme.CanvasBg;
            using (SolidBrush clear = new SolidBrush(parentBg)) g.FillRectangle(clear, ClientRectangle);

            RectangleF rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, _radius * GdiHelper.GetDpiScale(this)))
            using (SolidBrush fill = new SolidBrush(_useSubtleBg ? _theme.CardSubtle : _theme.Card))
            using (Pen border = new Pen(_theme.Border, 1f))
            {
                g.FillPath(fill, path);
                g.DrawPath(border, path);
            }
        }
    }

    internal sealed class FluentTextBox : Panel
    {
        private UiTheme _theme;
        private readonly TextBox _inner;
        private readonly string _placeholder;
        private readonly Font _cueFont;
        private Font _ownedInnerFont;
        private Font _ownedCueFont;
        private bool _focused;

        public TextBox Inner { get { return _inner; } }

        public new string Text
        {
            get { return _inner.Text; }
            set { _inner.Text = value; UpdateCueVisible(); }
        }

        public FluentTextBox(UiTheme theme, string placeholder = "", UiFonts fonts = null)
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            _theme = theme;
            _placeholder = placeholder ?? string.Empty;
            Height = 34;
            Padding = new Padding(10, 7, 10, 7);
            Cursor = Cursors.IBeam;

            _inner = new TextBox();
            _inner.BorderStyle = BorderStyle.None;
            _inner.Dock = DockStyle.Fill;
            if (fonts != null)
            {
                _inner.Font = fonts.Nav;
                _cueFont = fonts.Body;
            }
            else
            {
                _ownedInnerFont = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
                _ownedCueFont = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);
                _inner.Font = _ownedInnerFont;
                _cueFont = _ownedCueFont;
            }
            _inner.GotFocus += delegate { _focused = true; TabStop = false; Invalidate(); };
            _inner.LostFocus += delegate { _focused = false; UpdateCueVisible(); };
            _inner.TextChanged += delegate { UpdateCueVisible(); };
            Controls.Add(_inner);

            ApplyTheme(theme);
            UpdateCueVisible();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (_ownedInnerFont != null) { _ownedInnerFont.Dispose(); _ownedInnerFont = null; }
                if (_ownedCueFont != null) { _ownedCueFont.Dispose(); _ownedCueFont = null; }
            }
            base.Dispose(disposing);
        }

        public void FocusInput(bool selectAll = false)
        {
            if (!Enabled) return;
            if (!_inner.Visible) _inner.Visible = true;
            TabStop = false;
            if (!_inner.Focused) _inner.Focus();
            if (selectAll && _inner.TextLength > 0) _inner.SelectAll();
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            FocusInput();
        }

        protected override void OnEnter(EventArgs e)
        {
            base.OnEnter(e);
            FocusInput();
        }

        private void UpdateCueVisible()
        {
            bool showCue = !_focused && string.IsNullOrEmpty(_inner.Text) && !string.IsNullOrEmpty(_placeholder);
            _inner.Visible = !showCue;
            TabStop = showCue;
            Invalidate();
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            Color bg = Enabled ? theme.InputBg : theme.CardSubtle;
            BackColor = bg;
            _inner.BackColor = bg;
            _inner.ForeColor = theme.TextPrimary;
            Invalidate();
        }

        protected override void OnEnabledChanged(EventArgs e)
        {
            base.OnEnabledChanged(e);
            _inner.Enabled = Enabled;
            ApplyTheme(_theme);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            Color parentBg = Parent != null ? Parent.BackColor : _theme.Card;
            using (SolidBrush clear = new SolidBrush(parentBg)) g.FillRectangle(clear, ClientRectangle);

            float s = GdiHelper.GetDpiScale(this);
            RectangleF rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            Color fillCol = Enabled ? _theme.InputBg : _theme.CardSubtle;
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, 6f * s))
            using (SolidBrush fill = new SolidBrush(fillCol))
            using (Pen border = new Pen(_focused ? _theme.Accent : _theme.InputBorder, 1f))
            {
                g.FillPath(fill, path);
                g.DrawPath(border, path);
            }
            if (_focused && Enabled)
            {
                using (Pen accent = new Pen(_theme.Accent, Math.Max(2f, 2f * s)))
                {
                    g.DrawLine(accent, 6f * s, Height - 1.5f, Width - 6f * s, Height - 1.5f);
                }
            }
            if (!_inner.Visible && !string.IsNullOrEmpty(_placeholder))
            {
                Rectangle textRect = new Rectangle(Padding.Left, 0, Math.Max(4, Width - Padding.Horizontal), Height);
                TextRenderer.DrawText(g, _placeholder, _cueFont, textRect, _theme.TextMuted,
                    TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
            }
        }
    }

    internal sealed class NavButton : Control
    {
        private UiTheme _theme;
        private readonly UiFonts _fonts;
        private bool _selected;
        private bool _hover;
        private string _glyph;
        private string _badge;

        public bool Selected
        {
            get { return _selected; }
            set { if (_selected == value) return; _selected = value; Invalidate(); }
        }

        public string Badge
        {
            get { return _badge; }
            set { if (_badge == value) return; _badge = value; Invalidate(); }
        }

        public NavButton(string glyph, string title, UiTheme theme, UiFonts fonts)
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            _glyph = glyph;
            Text = title;
            _theme = theme;
            _fonts = fonts;
            Height = 40;
            Cursor = Cursors.Hand;
            Font = fonts.Nav;
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            Invalidate();
        }

        protected override void OnMouseEnter(EventArgs e) { base.OnMouseEnter(e); _hover = true; Invalidate(); }
        protected override void OnMouseLeave(EventArgs e) { base.OnMouseLeave(e); _hover = false; Invalidate(); }
        protected override void OnClick(EventArgs e) { Focus(); base.OnClick(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(this);

            Color parentBg = Parent != null ? Parent.BackColor : _theme.SidebarBg;
            using (SolidBrush clear = new SolidBrush(parentBg)) g.FillRectangle(clear, ClientRectangle);

            float mx = 4f * s;
            float my = 2f * s;
            RectangleF rect = new RectangleF(mx, my, Width - mx * 2f, Height - my * 2f);
            if (_selected || _hover)
            {
                using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, 7f * s))
                using (SolidBrush br = new SolidBrush(_selected ? _theme.NavSelected : _theme.NavHover))
                {
                    g.FillPath(br, path);
                    if (_selected)
                    {
                        using (Pen p = new Pen(_theme.Border, 1f)) g.DrawPath(p, path);
                    }
                }
            }

            if (_selected)
            {
                RectangleF bar = new RectangleF(6f * s, Height * 0.27f, 3.5f * s, Height * 0.46f);
                using (GraphicsPath bp = GdiHelper.CreateRoundRect(bar, 2f * s))
                using (SolidBrush br = new SolidBrush(_theme.Accent))
                    g.FillPath(br, bp);
            }

            Color fg = _selected ? _theme.TextPrimary : _theme.TextSecondary;
            Font textFont = _selected ? _fonts.NavBold : _fonts.Nav;
            int gx = (int)Math.Round(15 * s);
            int gw = (int)Math.Round(22 * s);
            Rectangle glyphRect = new Rectangle(gx, 0, gw, Height);
            TextRenderer.DrawText(g, _glyph, _fonts.Nav, glyphRect, _selected ? _theme.Accent : _theme.TextMuted,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);

            int textLeft = (int)Math.Round(42 * s);
            int rightPad = string.IsNullOrEmpty(_badge) ? (int)Math.Round(12 * s) : (int)Math.Round(48 * s);
            Rectangle textRect = new Rectangle(textLeft, 0, Math.Max(20, Width - textLeft - rightPad), Height);
            TextRenderer.DrawText(g, Text, textFont, textRect, fg,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);

            if (!string.IsNullOrEmpty(_badge))
            {
                Size bsz = TextRenderer.MeasureText(_badge, _fonts.Badge);
                int bw = Math.Max((int)Math.Round(24 * s), bsz.Width + (int)Math.Round(10 * s));
                int bh = Math.Max((int)Math.Round(20 * s), bsz.Height + (int)Math.Round(4 * s));
                Rectangle pillRect = new Rectangle(Width - bw - (int)Math.Round(14 * s), (Height - bh) / 2, bw, bh);
                using (GraphicsPath pp = GdiHelper.CreateRoundRect(pillRect, bh / 2f))
                using (SolidBrush pb = new SolidBrush(_selected ? _theme.AccentSoft : _theme.PillBg))
                    g.FillPath(pb, pp);
                TextRenderer.DrawText(g, _badge, _fonts.Badge, pillRect, _selected ? _theme.Accent : _theme.PillFg,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
            }
        }
    }

    internal enum MetricTone
    {
        Neutral,
        Success,
        Warning,
        Danger
    }

    internal sealed class MetricCard : Control
    {
        private UiTheme _theme;
        private readonly UiFonts _fonts;
        private string _label;
        private string _value;
        private string _badge;
        private MetricTone _tone;
        private bool _clickable;
        private bool _hover;

        public bool Clickable
        {
            get { return _clickable; }
            set
            {
                if (_clickable == value) return;
                _clickable = value;
                Cursor = value ? Cursors.Hand : Cursors.Default;
                Invalidate();
            }
        }

        public MetricCard(string label, string value, UiTheme theme, UiFonts fonts)
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            _label = label;
            _value = value;
            _tone = MetricTone.Neutral;
            _theme = theme;
            _fonts = fonts;
            Height = 72;
        }

        public void SetValue(string value, MetricTone tone, string badge = null)
        {
            _value = value ?? string.Empty;
            _tone = tone;
            _badge = badge;
            Invalidate();
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            Invalidate();
        }

        protected override void OnMouseEnter(EventArgs e) { base.OnMouseEnter(e); _hover = true; if (_clickable) Invalidate(); }
        protected override void OnMouseLeave(EventArgs e) { base.OnMouseLeave(e); _hover = false; if (_clickable) Invalidate(); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(this);

            Color parentBg = Parent != null ? Parent.BackColor : _theme.Card;
            using (SolidBrush clear = new SolidBrush(parentBg)) g.FillRectangle(clear, ClientRectangle);

            RectangleF rect = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            Color bgCol = (_clickable && _hover) ? _theme.ListHover : _theme.CardSubtle;
            Color bdCol = (_clickable && _hover) ? _theme.Accent : _theme.Border;
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, 8f * s))
            using (SolidBrush fill = new SolidBrush(bgCol))
            using (Pen border = new Pen(bdCol, 1f))
            {
                g.FillPath(fill, path);
                g.DrawPath(border, path);
            }

            Color dotColor = _theme.TextMuted;
            Color valColor = _theme.TextPrimary;
            Color badgeBg = _theme.PillBg;
            Color badgeFg = _theme.PillFg;
            if (_tone == MetricTone.Success) { dotColor = _theme.SuccessFg; valColor = _theme.SuccessFg; badgeBg = _theme.SuccessBg; badgeFg = _theme.SuccessFg; }
            else if (_tone == MetricTone.Warning) { dotColor = _theme.WarningFg; valColor = _theme.WarningFg; badgeBg = _theme.WarningBg; badgeFg = _theme.WarningFg; }
            else if (_tone == MetricTone.Danger) { dotColor = _theme.DangerFg; valColor = _theme.DangerFg; badgeBg = _theme.DangerBg; badgeFg = _theme.DangerFg; }

            int dotSize = Math.Max(6, (int)Math.Round(7 * s));
            int topRowY = (int)Math.Round(10 * s);
            int topRowH = (int)Math.Round(20 * s);
            using (SolidBrush dot = new SolidBrush(dotColor))
                g.FillEllipse(dot, (int)Math.Round(12 * s), topRowY + (topRowH - dotSize) / 2, dotSize, dotSize);

            int badgeReserve = 0;
            if (!string.IsNullOrEmpty(_badge))
            {
                Size bsz = TextRenderer.MeasureText(_badge, _fonts.Badge);
                int pad = (int)Math.Round(10 * s);
                int bw = Math.Min(Math.Max((int)Math.Round(34 * s), bsz.Width + pad), Math.Max((int)Math.Round(44 * s), Width - (int)Math.Round(76 * s)));
                int bh = Math.Max((int)Math.Round(19 * s), bsz.Height + (int)Math.Round(4 * s));
                Rectangle br = new Rectangle(Width - bw - (int)Math.Round(10 * s), topRowY + (topRowH - bh) / 2, bw, bh);
                using (GraphicsPath bp = GdiHelper.CreateRoundRect(br, 5f * s))
                using (SolidBrush bb = new SolidBrush(badgeBg))
                    g.FillPath(bb, bp);
                TextRenderer.DrawText(g, _badge, _fonts.Badge, br, badgeFg,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
                badgeReserve = bw + (int)Math.Round(14 * s);
            }

            int lx = (int)Math.Round(24 * s);
            Rectangle lRect = new Rectangle(lx, topRowY, Math.Max(10, Width - lx - (int)Math.Round(6 * s) - badgeReserve), topRowH);
            TextRenderer.DrawText(g, _label, _fonts.Caption, lRect, _theme.TextMuted,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);

            int vy = topRowY + topRowH + (int)Math.Round(4 * s);
            Rectangle vRect = new Rectangle((int)Math.Round(12 * s), vy, Math.Max(10, Width - (int)Math.Round(20 * s)), Math.Max(20, Height - vy - (int)Math.Round(8 * s)));
            TextRenderer.DrawText(g, _value, _fonts.MetricValue, vRect, valColor,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
        }
    }

    internal sealed class ModernListView : ListView
    {
        private UiTheme _theme;
        private readonly UiFonts _fonts;
        private readonly ImageList _rowSpacer = new ImageList();
        private int _hoverIndex = -1;
        public Func<ListViewItem, Bitmap> IconProvider;
        public int PillColumnIndex = -1;
        public int ResultColumnIndex = -1;

        internal static Color GetResultColor(UiTheme theme, string value)
        {
            if (string.Equals(value, "PASS", StringComparison.OrdinalIgnoreCase)) return theme.SuccessFg;
            if (string.Equals(value, "FAIL", StringComparison.OrdinalIgnoreCase)) return theme.DangerFg;
            if (value == "—" || value == "-") return theme.TextSecondary;
            return theme.WarningFg;
        }

        public ModernListView(UiTheme theme, UiFonts fonts)
        {
            _theme = theme;
            _fonts = fonts;
            View = View.Details;
            FullRowSelect = true;
            HideSelection = false;
            MultiSelect = true;
            ShowItemToolTips = true;
            BorderStyle = BorderStyle.None;
            HeaderStyle = ColumnHeaderStyle.Nonclickable;
            OwnerDraw = true;
            Font = fonts.Body;

            SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.EnableNotifyMessage, true);

            _rowSpacer.ColorDepth = ColorDepth.Depth32Bit;
            _rowSpacer.ImageSize = new Size(1, 36);
            SmallImageList = _rowSpacer;

            ApplyTheme(theme);
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            BackColor = theme.Card;
            ForeColor = theme.TextPrimary;
            UiTheme.ApplyScrollTheme(this, theme);
            Invalidate();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int rowHeight = GdiHelper.Scale(this, 36);
            if (_rowSpacer.ImageSize.Height != rowHeight)
            {
                _rowSpacer.ImageSize = new Size(1, Math.Max(30, rowHeight));
                SmallImageList = _rowSpacer;
            }
            UiTheme.ApplyScrollTheme(this, _theme);
        }

        protected override void OnNotifyMessage(Message m)
        {
            if (m.Msg != 0x14) base.OnNotifyMessage(m);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            ListViewHitTestInfo hit = HitTest(e.Location);
            int idx = hit.Item != null ? hit.Item.Index : -1;
            if (idx != _hoverIndex)
            {
                int prev = _hoverIndex;
                _hoverIndex = idx;
                InvalidateRow(prev);
                InvalidateRow(_hoverIndex);
            }
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            if (_hoverIndex >= 0)
            {
                int prev = _hoverIndex;
                _hoverIndex = -1;
                InvalidateRow(prev);
            }
        }

        private void InvalidateRow(int index)
        {
            if (index >= 0 && index < Items.Count)
            {
                // 使用 LVM_REDRAWITEMS 通知 SysListView32 同步重绘整行所有子项，避免局部失效时漏画其他列。
                try { RedrawItems(index, index, false); } catch { }
            }
        }

        protected override void OnDrawColumnHeader(DrawListViewColumnHeaderEventArgs e)
        {
            Graphics g = e.Graphics;
            float s = GdiHelper.GetDpiScale(this);
            using (SolidBrush bg = new SolidBrush(_theme.ListHeaderBg)) g.FillRectangle(bg, e.Bounds);
            using (Pen line = new Pen(_theme.Border, 1f))
                g.DrawLine(line, e.Bounds.Left, e.Bounds.Bottom - 1, e.Bounds.Right, e.Bounds.Bottom - 1);

            int pad = (int)Math.Round(10 * s);
            Rectangle tr = new Rectangle(e.Bounds.Left + pad, e.Bounds.Top, Math.Max(4, e.Bounds.Width - pad - (int)Math.Round(6 * s)), e.Bounds.Height);
            TextFormatFlags flags = TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine;
            if (e.Header.TextAlign == HorizontalAlignment.Right) flags |= TextFormatFlags.Right;
            else flags |= TextFormatFlags.Left;
            TextRenderer.DrawText(g, e.Header.Text, _fonts.SmallBold, tr, _theme.TextMuted, flags);
        }

        protected override void OnDrawItem(DrawListViewItemEventArgs e)
        {
            // View.Details 模式下不在 OnDrawItem 中涂抹整行背景：悬停局部重绘时系统可能不重触发其他列的 OnDrawSubItem，
            // 统一交由 OnDrawSubItem 按列裁剪绘制背景与文字，彻底杜绝鼠标移入时其他列文字消失。
        }

        protected override void OnDrawSubItem(DrawListViewSubItemEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(this);
            bool locked = e.Item.ForeColor == SystemColors.GrayText;

            Rectangle fullBounds = e.Item.GetBounds(ItemBoundsPortion.Entire);
            // WinForms View.Details 中 ColumnIndex == 0 的 e.Bounds 实际为整行宽度，必须收缩为第 0 列真实宽度，防止覆写后续列！
            Rectangle cellBounds = e.Bounds;
            if (e.ColumnIndex == 0 && Columns.Count > 1)
            {
                cellBounds = new Rectangle(e.Bounds.Left, e.Bounds.Top, Columns[0].Width, e.Bounds.Height);
            }
            else if (e.ColumnIndex == Columns.Count - 1 && fullBounds.Right > cellBounds.Right)
            {
                cellBounds = new Rectangle(cellBounds.Left, cellBounds.Top, fullBounds.Right - cellBounds.Left, cellBounds.Height);
            }

            System.Drawing.Drawing2D.GraphicsState savedState = g.Save();
            try
            {
                g.SetClip(cellBounds);
                using (SolidBrush baseBg = new SolidBrush(_theme.Card))
                    g.FillRectangle(baseBg, cellBounds);
                bool selected = e.Item.Selected;
                bool hovered = e.ItemIndex == _hoverIndex;
                if (selected || hovered)
                {
                    float mx = 4f * s;
                    float my = 2f * s;
                    RectangleF rowRect = new RectangleF(
                        fullBounds.Left + mx,
                        fullBounds.Top + my,
                        Math.Max(4f, fullBounds.Width - mx * 2f),
                        Math.Max(4f, fullBounds.Height - my * 2f));
                    using (GraphicsPath rp = GdiHelper.CreateRoundRect(rowRect, 6f * s))
                    using (SolidBrush br = new SolidBrush(selected ? _theme.ListSelected : _theme.ListHover))
                        g.FillPath(br, rp);
                }
            }
            finally
            {
                g.Restore(savedState);
            }

            if (e.ColumnIndex == 0)
            {
                int left = cellBounds.Left + (int)Math.Round(12 * s);
                Bitmap icon = IconProvider != null ? IconProvider(e.Item) : null;
                if (icon != null)
                {
                    int iconSize = Math.Min((int)Math.Round(20 * s), Math.Max((int)Math.Round(16 * s), cellBounds.Height - (int)Math.Round(14 * s)));
                    int top = cellBounds.Top + (cellBounds.Height - iconSize) / 2;
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    g.DrawImage(icon, new Rectangle(left, top, iconSize, iconSize));
                    left += iconSize + (int)Math.Round(10 * s);
                }
                Rectangle textRect = new Rectangle(left, cellBounds.Top, Math.Max(10, cellBounds.Right - left - (int)Math.Round(8 * s)), cellBounds.Height);
                Color fg = !Enabled ? _theme.TextMuted : (locked ? _theme.TextSecondary : _theme.TextPrimary);
                TextRenderer.DrawText(g, e.SubItem.Text, Font, textRect, fg,
                    TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.PathEllipsis | TextFormatFlags.SingleLine);
                return;
            }

            if (e.ColumnIndex == PillColumnIndex)
            {
                string label = e.SubItem.Text;
                Font pf = locked ? _fonts.SmallBold : _fonts.Caption;
                Size sz = TextRenderer.MeasureText(label, pf);
                int pw = Math.Min(e.Bounds.Width - (int)Math.Round(12 * s), sz.Width + (int)Math.Round(14 * s));
                int ph = Math.Max((int)Math.Round(22 * s), sz.Height + (int)Math.Round(5 * s));
                Rectangle pr = new Rectangle(e.Bounds.Left + (int)Math.Round(8 * s), e.Bounds.Top + (e.Bounds.Height - ph) / 2, Math.Max((int)Math.Round(20 * s), pw), ph);
                Color pbg = locked ? _theme.AccentSoft : _theme.PillBg;
                Color pfg = locked ? _theme.Accent : _theme.PillFg;
                using (GraphicsPath pp = GdiHelper.CreateRoundRect(pr, 5f * s))
                using (SolidBrush br = new SolidBrush(pbg)) g.FillPath(br, pp);
                TextRenderer.DrawText(g, label, pf, pr, pfg,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
                return;
            }

            int subPad = (int)Math.Round(8 * s);
            Rectangle subRect = new Rectangle(e.Bounds.Left + subPad, e.Bounds.Top, Math.Max(4, e.Bounds.Width - subPad * 2), e.Bounds.Height);
            TextFormatFlags subFlags = TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine;
            if (e.Header.TextAlign == HorizontalAlignment.Right) subFlags |= TextFormatFlags.Right;
            else subFlags |= TextFormatFlags.Left;
            Color color = _theme.TextSecondary;
            if (e.ColumnIndex == ResultColumnIndex)
                color = GetResultColor(_theme, e.SubItem.Text);
            TextRenderer.DrawText(g, e.SubItem.Text, Font, subRect, color, subFlags);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) _rowSpacer.Dispose();
            base.Dispose(disposing);
        }
    }

    internal sealed class FluentMenuRenderer : ToolStripProfessionalRenderer
    {
        private readonly UiTheme _theme;

        public FluentMenuRenderer(UiTheme theme)
            : base(new FluentMenuColorTable(theme))
        {
            _theme = theme;
            RoundedEdges = false;
        }

        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            using (SolidBrush br = new SolidBrush(_theme.Card))
                e.Graphics.FillRectangle(br, e.AffectedBounds);
        }

        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            Rectangle r = new Rectangle(0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1);
            using (Pen p = new Pen(_theme.Border, 1f))
                e.Graphics.DrawRectangle(p, r);
        }

        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            if (!e.Item.Enabled) return;
            if (e.Item.Selected)
            {
                e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                RectangleF r = new RectangleF(4f, 1f, e.Item.Width - 8f, e.Item.Height - 2f);
                using (GraphicsPath path = GdiHelper.CreateRoundRect(r, 5f))
                using (SolidBrush br = new SolidBrush(_theme.ListHover))
                    e.Graphics.FillPath(br, path);
            }
        }

        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            int y = e.Item.Height / 2;
            using (Pen p = new Pen(_theme.Border, 1f))
                e.Graphics.DrawLine(p, 10, y, e.Item.Width - 10, y);
        }

        protected override void OnRenderArrow(ToolStripArrowRenderEventArgs e)
        {
            e.ArrowColor = _theme.TextSecondary;
            base.OnRenderArrow(e);
        }

        private sealed class FluentMenuColorTable : ProfessionalColorTable
        {
            private readonly UiTheme _t;
            public FluentMenuColorTable(UiTheme t) { _t = t; }
            public override Color ToolStripDropDownBackground { get { return _t.Card; } }
            public override Color MenuBorder { get { return _t.Border; } }
            public override Color MenuItemBorder { get { return Color.Transparent; } }
            public override Color MenuItemSelected { get { return _t.ListHover; } }
            public override Color SeparatorDark { get { return _t.Border; } }
            public override Color SeparatorLight { get { return _t.Border; } }
            public override Color ImageMarginGradientBegin { get { return _t.Card; } }
            public override Color ImageMarginGradientMiddle { get { return _t.Card; } }
            public override Color ImageMarginGradientEnd { get { return _t.Card; } }
        }
    }

    internal sealed class ConfigForm : Form
    {
        private const string DefaultJsonHint = "完整 app-config.json 原文；日志级别、DNS 等其余字段在这里修改";

        private readonly TrayApplicationContext _ctx;
        private readonly UiFonts _fonts = new UiFonts();
        private readonly ToolTip _toolTip = new ToolTip();
        private readonly System.Windows.Forms.Timer _copyTimer = new System.Windows.Forms.Timer();
        private readonly System.Windows.Forms.Timer _sessionTimer = new System.Windows.Forms.Timer();
        private readonly CardPanel _sessionsCard;
        private readonly FluentButton _verifyBtn, _copyVerifyBtn;
        private readonly ModernListView _sessionList;
        private readonly Label _verifySummary, _trayWarning, _sessionStatus;
        private VerifyReport _verifyReport;
        private DateTime? _verifyTimestamp;
        private bool _showTrayWarning;
        private static int _verifyRunning;
        private bool _sessionBusy;
        private int _sessionGeneration;
        private readonly Dictionary<int, RouteRecheckState> _routeRechecks = new Dictionary<int, RouteRecheckState>();
        private readonly object _recheckGate = new object();
        private readonly List<RouteRecheckRequest> _pendingRouteRechecks = new List<RouteRecheckRequest>();
        private bool _updatingRoutesHeader;
        private UiTheme _theme;

        // 左侧导航与状态
        private readonly Panel _sidebar;
        private readonly Panel _brandBox;
        private readonly Panel _serviceCard;
        private readonly Panel _sidebarDivider;
        private readonly NavButton _navOverview;
        private readonly NavButton _navApps;
        private readonly NavButton _navExcludes;
        private readonly NavButton _navJson;
        private readonly NavButton _navRoutes;
        private readonly FluentButton _sideOpenDirBtn;
        private readonly Label _sidePathLabel;

        // 右侧页眉与页面容器
        private readonly Panel _contentRoot;
        private readonly Label _pageTitle;
        private readonly Label _pageSubtitle;
        private readonly Panel _pageHost;
        private readonly Panel _overviewPage;
        private readonly Panel _appsPage;
        private readonly Panel _excludesPage;
        private readonly Panel _jsonPage;
        private readonly Panel _routesPage;
        private readonly Panel _sessionsPage;
        private readonly NavButton _navSessions;
        private readonly TextBox _sessionTree;
        private int _selectedSessionPid;

        // 多路路由页
        private readonly CardPanel _routesHeaderCard;
        private readonly TableLayoutPanel _routesHeaderLayout;
        private readonly Label _routeStatusLabel;
        private readonly FluentButton _routeRefreshBtn;
        private readonly FluentButton _routeSubRefreshBtn;
        private readonly FluentButton _routePingAllBtn;
        private readonly FluentButton _routeSyncPfBtn;
        private readonly CardPanel _routesListCard;
        private readonly ModernListView _routeListView;
        private readonly CardPanel _routesActionCard;
        private readonly FluentTextBox _routeFilterBox;
        private readonly ComboBox _routeNodeCombo;
        private readonly FluentButton _routeSwitchBtn;
        private readonly FluentButton _routeOpenShellBtn;
        private readonly FluentTextBox _routeAliasBox;
        private readonly ComboBox _routeRegionCombo;
        private readonly FluentButton _routeSaveAliasBtn;
        private RoutesConfig _routesConfig;
        private Dictionary<string, MihomoProxyInfo> _mihomoSnapshot = new Dictionary<string, MihomoProxyInfo>(StringComparer.OrdinalIgnoreCase);
        private List<string> _selectedRouteCandidates = new List<string>();
        private volatile bool _routesBusy;
        private bool _routesLoadedOnce;
        private bool _routesConfigCorrupt;
        private volatile bool _elevatedBusy;
        private string _loadedDiskHash = "MISSING";

        // 概览与上游页
        private readonly CardPanel _upstreamCard;
        private readonly CardPanel _probeCard;
        private readonly CardPanel _summaryCard;
        private readonly FluentTextBox _hostBox;
        private readonly FluentTextBox _portBox;
        private readonly FluentButton _probeBtn;
        private readonly List<FluentButton> _presetChips = new List<FluentButton>();
        private readonly List<string> _presetEndpoints = new List<string>();
        private readonly MetricCard _metricTcp;
        private readonly MetricCard _metricUdp;
        private readonly MetricCard _metricHttp;
        private readonly MetricCard _metricIp;
        private readonly Label _probeDetailLabel;
        private readonly Label _summaryLabel;
        private readonly FluentButton _openShellBtn;
        private readonly FluentButton _openShellUsBtn;
        private readonly FluentButton _openShellSgBtn;
        private readonly FluentButton _toggleServiceBtn;
        private readonly FluentButton _openOfficialBtn;

        // 规则列表页与高级 JSON 页
        private readonly CardPanel _appsCard;
        private readonly CardPanel _excludesCard;
        private readonly CardPanel _jsonCard;
        private readonly EntryListPanel _appPanel;
        private readonly EntryListPanel _excludePanel;
        private readonly EntryIconCache _icons = new EntryIconCache();
        private readonly FluentButton _formatJsonBtn;
        private readonly FluentButton _validateBtn;
        private readonly Label _jsonHintLabel;
        private readonly Panel _jsonEditorFrame;
        private readonly TextBox _jsonEditor;

        // 底部固定操作栏
        private readonly Panel _footerBar;
        private readonly Panel _footerDivider;
        private readonly Panel _dirtyIndicator;
        private readonly Label _footerStatus;
        private readonly FluentButton _reloadDiskBtn;
        private readonly FluentButton _restartOnlyBtn;
        private readonly FluentButton _saveReloadBtn;

        // 状态与数据同步
        private readonly List<Label> _cardTitleLabels = new List<Label>();
        private readonly List<Label> _fieldLabels = new List<Label>();
        private int _activePage;
        private bool _serviceBannerInitialized;
        private bool _serviceRunning;
        private bool _serviceConfigStale;
        private bool _trackingLost;
        private string _liveEndpoint = "127.0.0.1:3066";
        private string _lastEgressIp;
        private string _lastEgressCountry;
        private string _savedText = string.Empty;
        // 区分手动修改的 JSON 与列表或输入框写入的 JSON，避免切页时覆盖尚未同步的输入。
        private string _visualText = string.Empty;
        private string _syncedHost = "127.0.0.1";
        private string _syncedPort = "3066";

        public ConfigForm(TrayApplicationContext ctx)
        {
            _ctx = ctx;
            _theme = UiTheme.Detect();

            Text = "xq_wintun 配置与热重载 (ProxiFyre)";
            AutoScaleMode = AutoScaleMode.Dpi;
            Size = new Size(1060, 680);
            MinimumSize = new Size(780, 600);
            StartPosition = FormStartPosition.CenterScreen;
            Font = _fonts.Body;
            Icon = TrayApplicationContext.CreateBadgeIcon();
            DoubleBuffered = true;

            _copyTimer.Interval = 1500;
            _copyTimer.Tick += OnCopyTimerTick;

            // 1. 底部常驻操作栏（先 Dock.Bottom，保证全宽贴底）
            _footerBar = new Panel();
            _footerBar.Dock = DockStyle.Bottom;
            _footerBar.Height = 58;
            _footerBar.Padding = new Padding(18, 0, 22, 0);

            _footerDivider = new Panel();
            _footerDivider.Dock = DockStyle.Top;
            _footerDivider.Height = 1;
            _footerBar.Controls.Add(_footerDivider);

            TableLayoutPanel footerGrid = new TableLayoutPanel();
            footerGrid.Dock = DockStyle.Fill;
            footerGrid.ColumnCount = 5;
            footerGrid.RowCount = 1;
            footerGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            footerGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            footerGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            footerGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            footerGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            _footerBar.Controls.Add(footerGrid);

            _dirtyIndicator = new DoubleBufferedPanel();
            _dirtyIndicator.Size = new Size(10, 10);
            _dirtyIndicator.Anchor = AnchorStyles.Left;
            _dirtyIndicator.Margin = new Padding(2, 0, 6, 0);
            _dirtyIndicator.Paint += OnPaintDirtyDot;
            footerGrid.Controls.Add(_dirtyIndicator, 0, 0);

            _footerStatus = new Label();
            _footerStatus.AutoSize = true;
            _footerStatus.Anchor = AnchorStyles.Left;
            _footerStatus.Font = _fonts.Body;
            _footerStatus.Text = "就绪";
            footerGrid.Controls.Add(_footerStatus, 1, 0);

            _reloadDiskBtn = new FluentButton("重新读取", ButtonVariant.Subtle, _theme, _fonts);
            _reloadDiskBtn.Anchor = AnchorStyles.Right;
            _reloadDiskBtn.Margin = new Padding(0, 0, 6, 0);
            _reloadDiskBtn.Click += delegate
            {
                if (ConfirmDiscard("重新读取磁盘配置")) LoadConfigFromDisk();
            };
            _toolTip.SetToolTip(_reloadDiskBtn, "重新读取磁盘配置 (F5)");
            footerGrid.Controls.Add(_reloadDiskBtn, 2, 0);

            _restartOnlyBtn = new FluentButton("仅重启服务", ButtonVariant.Secondary, _theme, _fonts);
            _restartOnlyBtn.Anchor = AnchorStyles.Right;
            _restartOnlyBtn.Margin = new Padding(0, 0, 8, 0);
            _restartOnlyBtn.Click += OnRestartOnly;
            footerGrid.Controls.Add(_restartOnlyBtn, 3, 0);

            _saveReloadBtn = new FluentButton("保存并刷新重加载", ButtonVariant.Primary, _theme, _fonts);
            _saveReloadBtn.Anchor = AnchorStyles.Right;
            _saveReloadBtn.Padding = new Padding(18, 6, 18, 6);
            _saveReloadBtn.UpdatePreferredWidth();
            _saveReloadBtn.Click += OnSaveAndReload;
            _toolTip.SetToolTip(_saveReloadBtn, "校验、写入配置并重启 ProxiFyreService (Ctrl+S)");
            footerGrid.Controls.Add(_saveReloadBtn, 4, 0);

            // 2. 左侧边栏
            _sidebar = new Panel();
            _sidebar.Dock = DockStyle.Left;
            _sidebar.Width = 224;
            _sidebar.Padding = new Padding(10, 12, 10, 12);

            _brandBox = new DoubleBufferedPanel();
            _brandBox.Dock = DockStyle.Top;
            _brandBox.Height = 56;
            _brandBox.Paint += OnPaintBrandHeader;

            _serviceCard = new DoubleBufferedPanel();
            _serviceCard.Dock = DockStyle.Top;
            _serviceCard.Height = 64;
            _serviceCard.Margin = new Padding(0, 6, 0, 14);
            _serviceCard.Paint += OnPaintServiceCard;

            Panel navSpacerTop = new Panel();
            navSpacerTop.Dock = DockStyle.Top;
            navSpacerTop.Height = 14;

            _navOverview = new NavButton("◎", "概览与上游", _theme, _fonts);
            _navOverview.Dock = DockStyle.Top;
            _navOverview.Click += delegate { SelectPage(0); };
            _toolTip.SetToolTip(_navOverview, "概览与上游 (Ctrl+1)");

            _navApps = new NavButton("▤", "代理程序", _theme, _fonts);
            _navApps.Dock = DockStyle.Top;
            _navApps.Click += delegate { SelectPage(1); };
            _toolTip.SetToolTip(_navApps, "代理程序 (Ctrl+2)");

            _navExcludes = new NavButton("⊘", "排除列表", _theme, _fonts);
            _navExcludes.Dock = DockStyle.Top;
            _navExcludes.Click += delegate { SelectPage(2); };
            _toolTip.SetToolTip(_navExcludes, "排除列表 (Ctrl+3)");

            _navJson = new NavButton("{}", "高级 JSON", _theme, _fonts);
            _navJson.Dock = DockStyle.Top;
            _navJson.Click += delegate { SelectPage(3); };
            _toolTip.SetToolTip(_navJson, "高级 JSON (Ctrl+4)");

            _navRoutes = new NavButton("⇄", "多路路由", _theme, _fonts);
            _navRoutes.Dock = DockStyle.Top;
            _navRoutes.Click += delegate { SelectPage(4); };
            _toolTip.SetToolTip(_navRoutes, "多路路由与节点热切换 (Ctrl+5)");

            _navSessions = new NavButton("▥", "活跃会话", _theme, _fonts);
            _navSessions.Dock = DockStyle.Top;
            _navSessions.Click += delegate { SelectPage(5); };
            _toolTip.SetToolTip(_navSessions, "活跃会话 (Ctrl+6)");

            Panel sideBottom = new Panel();
            sideBottom.Dock = DockStyle.Bottom;
            sideBottom.Height = 66;
            sideBottom.Padding = new Padding(4, 4, 4, 0);

            _sideOpenDirBtn = new FluentButton("打开配置所在目录", ButtonVariant.Subtle, _theme, _fonts);
            _sideOpenDirBtn.Dock = DockStyle.Top;
            _sideOpenDirBtn.Height = 32;
            _sideOpenDirBtn.Click += delegate { OpenConfigFolder(); };

            _sidePathLabel = new Label();
            _sidePathLabel.Dock = DockStyle.Bottom;
            _sidePathLabel.Height = 24;
            _sidePathLabel.Font = _fonts.Caption;
            _sidePathLabel.Text = "ProxiFyre\\app-config.json";
            _sidePathLabel.TextAlign = ContentAlignment.MiddleCenter;

            sideBottom.Controls.Add(_sideOpenDirBtn);
            sideBottom.Controls.Add(_sidePathLabel);

            // DockStyle.Top 的控件后添加者排在更上面，因此按从下到上添加
            _sidebar.Controls.Add(sideBottom);
            _sidebar.Controls.Add(_navSessions);
            _sidebar.Controls.Add(_navRoutes);
            _sidebar.Controls.Add(_navJson);
            _sidebar.Controls.Add(_navExcludes);
            _sidebar.Controls.Add(_navApps);
            _sidebar.Controls.Add(_navOverview);
            _sidebar.Controls.Add(navSpacerTop);
            _sidebar.Controls.Add(_serviceCard);
            _sidebar.Controls.Add(_brandBox);

            _sidebarDivider = new Panel();
            _sidebarDivider.Dock = DockStyle.Left;
            _sidebarDivider.Width = 1;

            // 3. 右侧主内容区
            _contentRoot = new Panel();
            _contentRoot.Dock = DockStyle.Fill;
            _contentRoot.Padding = new Padding(24, 14, 24, 12);

            Panel pageHeader = new Panel();
            pageHeader.Dock = DockStyle.Top;
            pageHeader.Height = 52;

            _pageTitle = new Label();
            _pageTitle.Dock = DockStyle.Top;
            _pageTitle.Height = 30;
            _pageTitle.Font = _fonts.Title;
            _pageTitle.TextAlign = ContentAlignment.MiddleLeft;

            _pageSubtitle = new Label();
            _pageSubtitle.Dock = DockStyle.Top;
            _pageSubtitle.Height = 22;
            _pageSubtitle.Font = _fonts.Body;
            _pageSubtitle.TextAlign = ContentAlignment.MiddleLeft;

            pageHeader.Controls.Add(_pageSubtitle);
            pageHeader.Controls.Add(_pageTitle);

            _pageHost = new Panel();
            _pageHost.Dock = DockStyle.Fill;
            _pageHost.Padding = new Padding(0, 6, 0, 0);

            _contentRoot.Controls.Add(_pageHost);
            _contentRoot.Controls.Add(pageHeader);

            // ===== 页面 0：概览与上游 =====
            _overviewPage = new Panel();
            _overviewPage.Dock = DockStyle.Fill;
            _overviewPage.AutoScroll = true;

            TableLayoutPanel ovStack = new TableLayoutPanel();
            ovStack.Dock = DockStyle.Top;
            ovStack.AutoSize = true;
            ovStack.ColumnCount = 1;
            ovStack.RowCount = 3;
            ovStack.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            for (int i = 0; i < ovStack.RowCount; i++) ovStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            _overviewPage.Controls.Add(ovStack);

            // 卡片 A：上游代理出口
            _upstreamCard = new CardPanel(_theme);
            _upstreamCard.Dock = DockStyle.Top;
            _upstreamCard.AutoSize = true;
            _upstreamCard.Padding = new Padding(16, 11, 16, 11);
            _upstreamCard.Margin = new Padding(0, 0, 0, 8);
            ovStack.Controls.Add(_upstreamCard, 0, 0);

            TableLayoutPanel upBody = new TableLayoutPanel();
            upBody.Dock = DockStyle.Top;
            upBody.AutoSize = true;
            upBody.ColumnCount = 1;
            upBody.RowCount = 3;
            upBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            _upstreamCard.Controls.Add(upBody);

            upBody.Controls.Add(MakeCardTitle("上游代理出口 (SOCKS5 / 混合端口)"), 0, 0);

            TableLayoutPanel epRow = new TableLayoutPanel();
            epRow.Dock = DockStyle.Top;
            epRow.AutoSize = true;
            epRow.ColumnCount = 5;
            epRow.RowCount = 1;
            epRow.Margin = new Padding(0, 8, 0, 8);
            epRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            epRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            epRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            epRow.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 96F));
            epRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            upBody.Controls.Add(epRow, 0, 1);

            epRow.Controls.Add(MakeFieldLabel("代理地址"), 0, 0);

            _hostBox = new FluentTextBox(_theme, "127.0.0.1 或局域网主机", _fonts);
            _hostBox.Dock = DockStyle.Fill;
            _hostBox.Margin = new Padding(6, 0, 14, 0);
            _hostBox.Text = _syncedHost;
            _hostBox.Inner.TextChanged += OnEndpointTextChanged;
            epRow.Controls.Add(_hostBox, 1, 0);

            epRow.Controls.Add(MakeFieldLabel("端口"), 2, 0);

            _portBox = new FluentTextBox(_theme, "3066", _fonts);
            _portBox.Dock = DockStyle.Fill;
            _portBox.Margin = new Padding(6, 0, 14, 0);
            _portBox.Text = _syncedPort;
            _portBox.Inner.TextChanged += OnEndpointTextChanged;
            epRow.Controls.Add(_portBox, 3, 0);

            _probeBtn = new FluentButton("立即探测", ButtonVariant.Primary, _theme, _fonts);
            _probeBtn.Anchor = AnchorStyles.Right;
            _probeBtn.Padding = new Padding(16, 6, 16, 6);
            _probeBtn.UpdatePreferredWidth();
            _probeBtn.Click += OnProbeClicked;
            epRow.Controls.Add(_probeBtn, 4, 0);

            FlowLayoutPanel chipRow = new FlowLayoutPanel();
            chipRow.Dock = DockStyle.Top;
            chipRow.AutoSize = true;
            chipRow.WrapContents = true;
            chipRow.Margin = new Padding(0, 2, 0, 0);
            Label presetLbl = MakeFieldLabel("填入预设");
            presetLbl.Margin = new Padding(0, 6, 10, 0);
            chipRow.Controls.Add(presetLbl);
            AddPresetChip(chipRow, "本机全局 · 3066", "127.0.0.1:3066");
            AddPresetChip(chipRow, "本机规则 · 7897", "127.0.0.1:7897");
            AddPresetChip(chipRow, "v2rayN 混合 · 16880", "127.0.0.1:16880");
            upBody.Controls.Add(chipRow, 0, 2);

            // 卡片 B：连通性与出口探测仪表盘
            _probeCard = new CardPanel(_theme);
            _probeCard.Dock = DockStyle.Top;
            _probeCard.AutoSize = true;
            _probeCard.Padding = new Padding(16, 11, 16, 11);
            _probeCard.Margin = new Padding(0, 0, 0, 8);
            ovStack.Controls.Add(_probeCard, 0, 1);

            TableLayoutPanel probeBody = new TableLayoutPanel();
            probeBody.Dock = DockStyle.Top;
            probeBody.AutoSize = true;
            probeBody.ColumnCount = 1;
            probeBody.RowCount = 3;
            probeBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            _probeCard.Controls.Add(probeBody);

            probeBody.Controls.Add(MakeCardTitle("链路连通性与公网出口探测"), 0, 0);

            TableLayoutPanel metricsGrid = new TableLayoutPanel();
            metricsGrid.Dock = DockStyle.Top;
            metricsGrid.Height = 70;
            metricsGrid.ColumnCount = 4;
            metricsGrid.RowCount = 1;
            metricsGrid.Margin = new Padding(0, 7, 0, 6);
            metricsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 20F));
            metricsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 24F));
            metricsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 22F));
            metricsGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 34F));

            _metricTcp = new MetricCard("SOCKS5 TCP", "未探测", _theme, _fonts);
            _metricTcp.Dock = DockStyle.Fill;
            _metricTcp.Margin = new Padding(0, 0, 10, 0);
            metricsGrid.Controls.Add(_metricTcp, 0, 0);

            _metricUdp = new MetricCard("UDP ASSOCIATE", "未探测", _theme, _fonts);
            _metricUdp.Dock = DockStyle.Fill;
            _metricUdp.Margin = new Padding(0, 0, 10, 0);
            metricsGrid.Controls.Add(_metricUdp, 1, 0);

            _metricHttp = new MetricCard("HTTP 混合端口", "未探测", _theme, _fonts);
            _metricHttp.Dock = DockStyle.Fill;
            _metricHttp.Margin = new Padding(0, 0, 10, 0);
            metricsGrid.Controls.Add(_metricHttp, 2, 0);

            _metricIp = new MetricCard("当前出口 IP", "未探测", _theme, _fonts);
            _metricIp.Dock = DockStyle.Fill;
            _metricIp.Margin = new Padding(0);
            _metricIp.Click += OnMetricIpClicked;
            metricsGrid.Controls.Add(_metricIp, 3, 0);
            probeBody.Controls.Add(metricsGrid, 0, 1);

            _probeDetailLabel = new Label();
            _probeDetailLabel.Dock = DockStyle.Top;
            _probeDetailLabel.AutoSize = true;
            _probeDetailLabel.Font = _fonts.Small;
            _probeDetailLabel.Text = "点击「立即探测」异步验证 SOCKS5 TCP / UDP ASSOCIATE、HTTP 混合能力与公网出口 IP";
            probeBody.Controls.Add(_probeDetailLabel, 0, 2);

            // 自检结果显示在多路路由页的摘要和槽位列表中，不再建立独立结果卡片。
            _verifyBtn = new FluentButton("端到端自检", ButtonVariant.Primary, _theme, _fonts);
            _verifyBtn.Click += OnVerifyClicked;
            _copyVerifyBtn = new FluentButton("复制结果", ButtonVariant.Secondary, _theme, _fonts);
            _copyVerifyBtn.Enabled = false;
            _copyVerifyBtn.Click += delegate
            {
                try { Clipboard.SetText(_verifyReport.CopyText()); }
                catch (ExternalException) { _footerStatus.Text = "剪贴板暂时不可用，请重试。"; }
            };
            _verifySummary = MakeOverviewHint("尚未进行端到端自检");
            _trayWarning = MakeOverviewHint("托盘位于 [TUN] 进程树中，自检结果可能有误。请退出托盘并从开始菜单重新启动。");
            _trayWarning.Visible = false;

            // 卡片 D：只读进程快照
            _sessionStatus = MakeOverviewHint("正在读取会话…");
            _sessionList = MakeOverviewList(new[] { "出口", "端口", "启动壳 PID", "运行时长", "直接子程序", "后代数" },
                                            new[] { 94, 64, 92, 94, 205, 70 });
            _sessionList.SelectedIndexChanged += delegate
            {
                if (_sessionList.SelectedItems.Count == 0) return;
                int pid;
                if (int.TryParse(_sessionList.SelectedItems[0].SubItems[2].Text, out pid)) _selectedSessionPid = pid;
                RenderSelectedSessionTree();
            };
            _sessionsCard = MakeOverviewCard(MakeCardTitle("活跃 [TUN] 会话"), _sessionStatus, _sessionList);
            // 活跃会话卡片在独立页面显示
            _sessionTimer.Interval = 5000;
            _sessionTimer.Tick += delegate { RefreshSessions(); };
            Resize += delegate { UpdateSessionTimer(); };

            // 卡片 E：规则摘要与快捷操作
            _summaryCard = new CardPanel(_theme);
            _summaryCard.Dock = DockStyle.Top;
            _summaryCard.AutoSize = true;
            _summaryCard.Padding = new Padding(16, 11, 16, 11);
            _summaryCard.Margin = new Padding(0);
            ovStack.Controls.Add(_summaryCard, 0, 2);

            TableLayoutPanel sumBody = new TableLayoutPanel();
            sumBody.Dock = DockStyle.Top;
            sumBody.AutoSize = true;
            sumBody.ColumnCount = 1;
            sumBody.RowCount = 3;
            sumBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            _summaryCard.Controls.Add(sumBody);

            sumBody.Controls.Add(MakeCardTitle("规则摘要与快捷操作"), 0, 0);

            _summaryLabel = new Label();
            _summaryLabel.Dock = DockStyle.Top;
            _summaryLabel.AutoSize = true;
            _summaryLabel.Margin = new Padding(0, 5, 0, 8);
            _summaryLabel.Font = _fonts.Body;
            _summaryLabel.Text = "正在读取规则摘要...";
            sumBody.Controls.Add(_summaryLabel, 0, 1);

            FlowLayoutPanel sumActions = new FlowLayoutPanel();
            sumActions.Dock = DockStyle.Top;
            sumActions.AutoSize = true;
            sumActions.WrapContents = true;

            _openShellBtn = new FluentButton("打开终端", ButtonVariant.Secondary, _theme, _fonts);
            _openShellBtn.Margin = new Padding(0, 0, 6, 0);
            _openShellBtn.Click += delegate { if (_ctx != null) _ctx.OpenShell(""); };
            _toolTip.SetToolTip(_openShellBtn, "打开默认 [TUN] 透明代理终端");
            sumActions.Controls.Add(_openShellBtn);

            _openShellUsBtn = new FluentButton("TUN:US", ButtonVariant.Secondary, _theme, _fonts);
            _openShellUsBtn.Padding = new Padding(10, 6, 10, 6);
            _openShellUsBtn.UpdatePreferredWidth();
            _openShellUsBtn.Margin = new Padding(0, 0, 6, 0);
            _openShellUsBtn.Click += delegate { if (_ctx != null) _ctx.OpenShell("US"); };
            _toolTip.SetToolTip(_openShellUsBtn, "打开 [TUN:US] 透明代理终端");
            sumActions.Controls.Add(_openShellUsBtn);

            _openShellSgBtn = new FluentButton("TUN:SG", ButtonVariant.Secondary, _theme, _fonts);
            _openShellSgBtn.Padding = new Padding(10, 6, 10, 6);
            _openShellSgBtn.UpdatePreferredWidth();
            _openShellSgBtn.Margin = new Padding(0, 0, 12, 0);
            _openShellSgBtn.Click += delegate { if (_ctx != null) _ctx.OpenShell("SG"); };
            _toolTip.SetToolTip(_openShellSgBtn, "打开 [TUN:SG] 透明代理终端");
            sumActions.Controls.Add(_openShellSgBtn);

            _toggleServiceBtn = new FluentButton("停止服务", ButtonVariant.Danger, _theme, _fonts);
            _toggleServiceBtn.Margin = new Padding(0, 0, 8, 0);
            _toggleServiceBtn.Click += OnToggleService;
            _toolTip.SetToolTip(_toggleServiceBtn, "启动或停止 ProxiFyreService（需要 UAC 提权）");
            sumActions.Controls.Add(_toggleServiceBtn);

            _openOfficialBtn = new FluentButton("ProxiFyreUI", ButtonVariant.Secondary, _theme, _fonts);
            _openOfficialBtn.Margin = new Padding(0);
            _openOfficialBtn.Click += delegate { OpenOfficialUi(); };
            _toolTip.SetToolTip(_openOfficialBtn, "打开 ProxiFyre 官方图形界面");
            sumActions.Controls.Add(_openOfficialBtn);

            sumBody.Controls.Add(sumActions, 0, 2);

            // ===== 页面 1：代理程序 =====
            _appsPage = new Panel();
            _appsPage.Dock = DockStyle.Fill;
            _appsCard = new CardPanel(_theme);
            _appsCard.Dock = DockStyle.Fill;
            _appsCard.Padding = new Padding(16, 14, 16, 14);
            _appPanel = new EntryListPanel(false, _icons, _theme, _fonts);
            _appPanel.AddRequested += delegate (IList<string> entries) { EditEntries(entries, false, true); };
            _appPanel.RemoveRequested += delegate (IList<string> entries) { EditEntries(entries, false, false); };
            _appPanel.FixJsonRequested += delegate { SelectPage(3); };
            _appsCard.Controls.Add(_appPanel);
            _appsPage.Controls.Add(_appsCard);

            // ===== 页面 2：排除列表 =====
            _excludesPage = new Panel();
            _excludesPage.Dock = DockStyle.Fill;
            _excludesCard = new CardPanel(_theme);
            _excludesCard.Dock = DockStyle.Fill;
            _excludesCard.Padding = new Padding(16, 14, 16, 14);
            _excludePanel = new EntryListPanel(true, _icons, _theme, _fonts);
            _excludePanel.AddRequested += delegate (IList<string> entries) { EditEntries(entries, true, true); };
            _excludePanel.RemoveRequested += delegate (IList<string> entries) { EditEntries(entries, true, false); };
            _excludePanel.FixJsonRequested += delegate { SelectPage(3); };
            _excludesCard.Controls.Add(_excludePanel);
            _excludesPage.Controls.Add(_excludesCard);

            // ===== 页面 3：高级 JSON =====
            _jsonPage = new Panel();
            _jsonPage.Dock = DockStyle.Fill;
            _jsonCard = new CardPanel(_theme);
            _jsonCard.Dock = DockStyle.Fill;
            _jsonCard.Padding = new Padding(16, 14, 16, 14);
            _jsonPage.Controls.Add(_jsonCard);

            TableLayoutPanel jsonLayout = new TableLayoutPanel();
            jsonLayout.Dock = DockStyle.Fill;
            jsonLayout.ColumnCount = 1;
            jsonLayout.RowCount = 2;
            jsonLayout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            _jsonCard.Controls.Add(jsonLayout);

            FlowLayoutPanel jsonTools = new FlowLayoutPanel();
            jsonTools.Dock = DockStyle.Top;
            jsonTools.AutoSize = true;
            jsonTools.Margin = new Padding(0, 0, 0, 10);

            _formatJsonBtn = new FluentButton("格式化 JSON", ButtonVariant.Secondary, _theme, _fonts);
            _formatJsonBtn.Margin = new Padding(0, 0, 8, 0);
            _formatJsonBtn.Click += OnFormatJson;
            jsonTools.Controls.Add(_formatJsonBtn);

            _validateBtn = new FluentButton("仅校验 JSON", ButtonVariant.Secondary, _theme, _fonts);
            _validateBtn.Margin = new Padding(0, 0, 12, 0);
            _validateBtn.Click += OnValidateOnly;
            jsonTools.Controls.Add(_validateBtn);

            _jsonHintLabel = new Label();
            _jsonHintLabel.AutoSize = true;
            _jsonHintLabel.Anchor = AnchorStyles.Left;
            _jsonHintLabel.Font = _fonts.Small;
            _jsonHintLabel.Padding = new Padding(0, 7, 0, 0);
            _jsonHintLabel.Text = DefaultJsonHint;
            jsonTools.Controls.Add(_jsonHintLabel);
            jsonLayout.Controls.Add(jsonTools, 0, 0);

            _jsonEditorFrame = new DoubleBufferedPanel();
            _jsonEditorFrame.Dock = DockStyle.Fill;
            _jsonEditorFrame.Padding = new Padding(8, 8, 4, 8);
            _jsonEditorFrame.Paint += OnPaintEditorFrame;

            _jsonEditor = new TextBox();
            _jsonEditor.BorderStyle = BorderStyle.None;
            _jsonEditor.Multiline = true;
            _jsonEditor.ScrollBars = ScrollBars.Both;
            _jsonEditor.WordWrap = false;
            _jsonEditor.AcceptsTab = true;
            _jsonEditor.Dock = DockStyle.Fill;
            _jsonEditor.Font = _fonts.Code;
            _jsonEditor.Leave += delegate { RefreshAfterJsonEdit(); };
            _jsonEditor.TextChanged += delegate { UpdateDirtyIndicator(); };
            _jsonEditorFrame.Controls.Add(_jsonEditor);
            jsonLayout.Controls.Add(_jsonEditorFrame, 0, 1);

            // === 页面 5：多路路由（Mihomo Named Pipe / Clash API 免 UAC 热切换）===
            _routesPage = new Panel();
            _routesPage.Dock = DockStyle.Fill;

            TableLayoutPanel routesStack = new TableLayoutPanel();
            routesStack.Dock = DockStyle.Fill;
            routesStack.ColumnCount = 1;
            routesStack.RowCount = 3;
            routesStack.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            routesStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            routesStack.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            routesStack.RowStyles.Add(new RowStyle(SizeType.Absolute, 80F));
            _routesPage.Controls.Add(routesStack);
            _routesHeaderCard = new CardPanel(_theme);
            _routesHeaderCard.Dock = DockStyle.Top;
            _routesHeaderCard.AutoSize = false;
            _routesHeaderCard.Padding = new Padding(8, 0, 8, 0);
            _routesHeaderCard.Margin = new Padding(0);

            _routesHeaderLayout = new TableLayoutPanel();
            _routesHeaderLayout.Dock = DockStyle.Top;
            _routesHeaderLayout.AutoSize = true;
            _routesHeaderLayout.ColumnCount = 1;
            _routesHeaderLayout.RowCount = 4;
            _routesHeaderLayout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            for (int i = 0; i < _routesHeaderLayout.RowCount; i++) _routesHeaderLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            _routesHeaderCard.Controls.Add(_routesHeaderLayout);
            _routesHeaderLayout.SizeChanged += delegate { UpdateRoutesHeaderLayout(); };

            _routeStatusLabel = new Label();
            _routeStatusLabel.Dock = DockStyle.Top;
            _routeStatusLabel.AutoSize = true;
            _routeStatusLabel.AutoEllipsis = true;
            _routeStatusLabel.TextAlign = ContentAlignment.MiddleLeft;
            _routeStatusLabel.Font = _fonts.Body;
            _routeStatusLabel.Text = "正在检测 Clash Verge / Mihomo 控制接口...";
            _routeStatusLabel.Margin = new Padding(0);
            _routesHeaderLayout.Controls.Add(_routeStatusLabel, 0, 0);

            FlowLayoutPanel rhBtns = new FlowLayoutPanel();
            rhBtns.Dock = DockStyle.Top;
            rhBtns.AutoSize = true;
            rhBtns.WrapContents = true;
            rhBtns.FlowDirection = FlowDirection.LeftToRight;
            rhBtns.Margin = new Padding(0);

            _routeRefreshBtn = new FluentButton("刷新状态", ButtonVariant.Secondary, _theme, _fonts);
            _routeRefreshBtn.Margin = new Padding(0, 0, 8, 0);
            _routeRefreshBtn.Click += delegate { RefreshRoutesAsync(false); };
            rhBtns.Controls.Add(_routeRefreshBtn);

            _routeSubRefreshBtn = new FluentButton("刷新订阅", ButtonVariant.Secondary, _theme, _fonts);
            _routeSubRefreshBtn.Margin = new Padding(0, 0, 8, 0);
            _routeSubRefreshBtn.Click += OnRefreshProvidersClick;
            rhBtns.Controls.Add(_routeSubRefreshBtn);

            _routePingAllBtn = new FluentButton("全部测速", ButtonVariant.Secondary, _theme, _fonts);
            _routePingAllBtn.Margin = new Padding(0, 0, 8, 0);
            _routePingAllBtn.Click += OnPingAllRoutesClick;
            rhBtns.Controls.Add(_routePingAllBtn);

            _routeSyncPfBtn = new FluentButton("同步槽位到 ProxiFyre", ButtonVariant.Primary, _theme, _fonts);
            _routeSyncPfBtn.Padding = new Padding(14, 6, 14, 6);
            _routeSyncPfBtn.UpdatePreferredWidth();
            _routeSyncPfBtn.Margin = new Padding(0);
            _routeSyncPfBtn.Click += OnSyncRoutesToProxiFyreClick;
            rhBtns.Controls.Add(_routeSyncPfBtn);

            _routesHeaderLayout.Controls.Add(rhBtns, 0, 1);
            TableLayoutPanel verifyRow = new TableLayoutPanel {
                Dock = DockStyle.Top, AutoSize = true, ColumnCount = 3, RowCount = 1, Margin = new Padding(0)
            };
            verifyRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            verifyRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            verifyRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            _verifyBtn.Margin = new Padding(0, 0, 8, 0);
            verifyRow.Controls.Add(_verifyBtn, 0, 0);
            _copyVerifyBtn.Margin = new Padding(0, 0, 8, 0);
            verifyRow.Controls.Add(_copyVerifyBtn, 1, 0);
            _verifySummary.Dock = DockStyle.Fill;
            _verifySummary.AutoSize = false;
            _verifySummary.Visible = true;
            _verifySummary.MinimumSize = new Size(0, _fonts.Small.Height + 2);
            _verifySummary.AutoEllipsis = true;
            _verifySummary.TextAlign = ContentAlignment.MiddleLeft;
            verifyRow.Controls.Add(_verifySummary, 2, 0);
            _routesHeaderLayout.Controls.Add(verifyRow, 0, 2);
            _trayWarning.Dock = DockStyle.Top;
            _trayWarning.AutoSize = false;
            _trayWarning.Height = _fonts.Small.Height + 2;
            _trayWarning.AutoEllipsis = true;
            _trayWarning.TextAlign = ContentAlignment.MiddleLeft;
            _trayWarning.Margin = new Padding(0);
            _toolTip.SetToolTip(_trayWarning, _trayWarning.Text);
            _routesHeaderLayout.Controls.Add(_trayWarning, 0, 3);
            UpdateRoutesHeaderLayout();
            routesStack.Controls.Add(_routesHeaderCard, 0, 0);

            _routesListCard = new CardPanel(_theme);
            _routesListCard.Dock = DockStyle.Fill;
            _routesListCard.Padding = new Padding(12, 6, 12, 6);
            _routesListCard.Margin = new Padding(0, 0, 0, 8);

            _routeListView = new ModernListView(_theme, _fonts);
            _routeListView.Dock = DockStyle.Fill;
            _routeListView.MultiSelect = false;
            _routeListView.Columns.Add("别名", 70);
            _routeListView.Columns.Add("端口", 60);
            _routeListView.Columns.Add("分组", 84);
            _routeListView.Columns.Add("当前上游节点", 138);
            _routeListView.Columns.Add("延迟", 74);
            _routeListView.Columns.Add("地区", 42);
            _routeListView.Columns.Add("PF", 64);
            _routeListView.Columns.Add("出口", 42);
            _routeListView.Columns.Add("自检", 68);
            _routeListView.ResultColumnIndex = 8;
            _routeListView.Resize += delegate { UpdateRouteColumnWidths(); };
            _routeListView.SelectedIndexChanged += delegate { PopulateSelectedRouteEditor(); };
            _routeListView.DoubleClick += delegate { OpenSelectedRouteShell(); };
            _routesListCard.Controls.Add(_routeListView);
            routesStack.Controls.Add(_routesListCard, 0, 1);

            _routesActionCard = new CardPanel(_theme);
            _routesActionCard.Dock = DockStyle.Fill;
            _routesActionCard.Padding = new Padding(12, 0, 12, 0);
            _routesActionCard.Margin = new Padding(0);

            TableLayoutPanel raGrid = new TableLayoutPanel();
            raGrid.Dock = DockStyle.Fill;
            raGrid.ColumnCount = 5;
            raGrid.RowCount = 2;
            raGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            raGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 128F));
            raGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            raGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            raGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            raGrid.RowStyles.Add(new RowStyle(SizeType.Percent, 50F));
            raGrid.RowStyles.Add(new RowStyle(SizeType.Percent, 50F));
            _routesActionCard.Controls.Add(raGrid);

            raGrid.Controls.Add(MakeFieldLabel("切换节点"), 0, 0);
            _routeFilterBox = new FluentTextBox(_theme, "筛选关键词...", _fonts);
            _routeFilterBox.Height = 30;
            _routeFilterBox.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            _routeFilterBox.Margin = new Padding(8, 0, 8, 4);
            _routeFilterBox.Inner.TextChanged += delegate { RebuildNodeComboItems(); };
            raGrid.Controls.Add(_routeFilterBox, 1, 0);

            _routeNodeCombo = new ComboBox();
            _routeNodeCombo.DropDownStyle = ComboBoxStyle.DropDownList;
            _routeNodeCombo.FlatStyle = FlatStyle.Flat;
            _routeNodeCombo.Font = _fonts.Body;
            _routeNodeCombo.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            _routeNodeCombo.Margin = new Padding(0, 0, 8, 4);
            raGrid.Controls.Add(_routeNodeCombo, 2, 0);

            _routeSwitchBtn = new FluentButton("立即热切换", ButtonVariant.Primary, _theme, _fonts);
            _routeSwitchBtn.Anchor = AnchorStyles.Right;
            _routeSwitchBtn.Margin = new Padding(0, 0, 8, 4);
            _routeSwitchBtn.Click += OnSwitchRouteNodeClick;
            raGrid.Controls.Add(_routeSwitchBtn, 3, 0);

            _routeOpenShellBtn = new FluentButton("打开此路由终端", ButtonVariant.Secondary, _theme, _fonts);
            _routeOpenShellBtn.Anchor = AnchorStyles.Right;
            _routeOpenShellBtn.Margin = new Padding(0, 0, 0, 4);
            _routeOpenShellBtn.Click += delegate { OpenSelectedRouteShell(); };
            raGrid.Controls.Add(_routeOpenShellBtn, 4, 0);

            raGrid.Controls.Add(MakeFieldLabel("槽位别名"), 0, 1);
            _routeAliasBox = new FluentTextBox(_theme, "如 us / jp", _fonts);
            _routeAliasBox.Height = 30;
            _routeAliasBox.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            _routeAliasBox.Margin = new Padding(8, 2, 8, 0);
            raGrid.Controls.Add(_routeAliasBox, 1, 1);

            FlowLayoutPanel regRow = new FlowLayoutPanel();
            regRow.AutoSize = true;
            regRow.WrapContents = false;
            regRow.FlowDirection = FlowDirection.LeftToRight;
            regRow.Anchor = AnchorStyles.Left;
            regRow.Margin = new Padding(0, 2, 0, 0);
            Label regLbl = MakeFieldLabel("默认地区");
            regLbl.Margin = new Padding(0, 5, 8, 0);
            regRow.Controls.Add(regLbl);

            _routeRegionCombo = new ComboBox();
            _routeRegionCombo.DropDownStyle = ComboBoxStyle.DropDownList;
            _routeRegionCombo.FlatStyle = FlatStyle.Flat;
            _routeRegionCombo.Font = _fonts.Body;
            _routeRegionCombo.Width = 96;
            _routeRegionCombo.Margin = new Padding(0, 2, 0, 0);
            _routeRegionCombo.Items.Add("无");
            foreach (string reg in Program.SupportedRegions)
                _routeRegionCombo.Items.Add(reg);
            _routeRegionCombo.SelectedIndex = 0;
            regRow.Controls.Add(_routeRegionCombo);
            raGrid.Controls.Add(regRow, 2, 1);

            _routeSaveAliasBtn = new FluentButton("保存别名 (免 UAC)", ButtonVariant.Secondary, _theme, _fonts);
            _routeSaveAliasBtn.Anchor = AnchorStyles.Left;
            _routeSaveAliasBtn.Margin = new Padding(0, 2, 0, 0);
            _routeSaveAliasBtn.Click += OnSaveRouteAliasClick;
            raGrid.Controls.Add(_routeSaveAliasBtn, 3, 1);
            raGrid.SetColumnSpan(_routeSaveAliasBtn, 2);

            routesStack.Controls.Add(_routesActionCard, 0, 2);

            _sessionsPage = new Panel { Dock = DockStyle.Fill, AutoScroll = true };
            TableLayoutPanel sessionStack = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2 };
            sessionStack.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            sessionStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            sessionStack.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            sessionStack.Controls.Add(_sessionsCard, 0, 0);
            CardPanel treeCard = new CardPanel(_theme) {
                Dock = DockStyle.Fill, Padding = new Padding(16, 11, 16, 11), Margin = new Padding(0, 8, 0, 0)
            };
            TableLayoutPanel treeLayout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2 };
            treeLayout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            treeLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            treeLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            treeLayout.Controls.Add(MakeCardTitle("选中会话的进程树"), 0, 0);
            _sessionTree = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both, Dock = DockStyle.Fill, MinimumSize = new Size(0, 150), Font = _fonts.Small, BackColor = _theme.Card, BorderStyle = BorderStyle.None };
            treeLayout.Controls.Add(_sessionTree, 0, 1);
            treeCard.Controls.Add(treeLayout);
            sessionStack.Controls.Add(treeCard, 0, 1);
            _sessionsPage.Controls.Add(sessionStack);
            _sessionsPage.VisibleChanged += delegate { UpdateSessionTimer(); };

            _pageHost.Controls.Add(_overviewPage);
            _pageHost.Controls.Add(_appsPage);
            _pageHost.Controls.Add(_excludesPage);
            _pageHost.Controls.Add(_jsonPage);
            _pageHost.Controls.Add(_routesPage);
            _pageHost.Controls.Add(_sessionsPage);

            // 组装顶层容器（Dock 优先级：先加入 Fill，再加入左右分隔与底部栏，确保 Fill 居中心）
            Controls.Add(_contentRoot);
            Controls.Add(_sidebarDivider);
            Controls.Add(_sidebar);
            Controls.Add(_footerBar);

            HandleCreated += delegate
            {
                UiTheme.ApplyWindowChrome(this, _theme);
                UiTheme.ApplyScrollTheme(_jsonEditor, _theme);
                UiTheme.ApplyScrollTheme(_overviewPage, _theme);
            };
            Shown += delegate
            {
                _hostBox.Inner.SelectionLength = 0;
                _navOverview.Focus();
            };
            FormClosing += OnFormClosingConfirm;
            SystemEvents.UserPreferenceChanged += OnSystemPreferenceChanged;

            ApplyTheme(_theme);
            SelectPage(0);
            LoadConfigFromDisk();
            bool svcUp = Program.IsServiceRunning();
            string initEp = (!string.IsNullOrEmpty(_hostBox.Text) && !string.IsNullOrEmpty(_portBox.Text))
                ? (_hostBox.Text + ":" + _portBox.Text)
                : null;
            UpdateServiceStatusBanner(svcUp, initEp, svcUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == (Keys.Control | Keys.S))
            {
                OnSaveAndReload(this, EventArgs.Empty);
                return true;
            }
            if (keyData == Keys.F5)
            {
                if (_elevatedBusy || (_ctx != null && _ctx.IsElevatedOpBusy())) return true;
                if (ConfirmDiscard("重新读取磁盘配置")) LoadConfigFromDisk();
                return true;
            }
            if (keyData == (Keys.Control | Keys.D1)) { SelectPage(0); return true; }
            if (keyData == (Keys.Control | Keys.D2)) { SelectPage(1); return true; }
            if (keyData == (Keys.Control | Keys.D3)) { SelectPage(2); return true; }
            if (keyData == (Keys.Control | Keys.D4)) { SelectPage(3); return true; }
            if (keyData == (Keys.Control | Keys.D5)) { SelectPage(4); return true; }
            if (keyData == (Keys.Control | Keys.D6)) { SelectPage(5); return true; }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        private Label MakeOverviewHint(string text)
        {
            return new Label { Text = text, Font = _fonts.Small, Dock = DockStyle.Top, AutoSize = true, UseMnemonic = false };
        }

        private ModernListView MakeOverviewList(string[] headers, int[] widths)
        {
            ModernListView list = new ModernListView(_theme, _fonts) {
                Dock = DockStyle.Top, Visible = false, Font = _fonts.Small
            };
            for (int i = 0; i < headers.Length; i++) list.Columns.Add(headers[i], widths[i]);
            return list;
        }

        private CardPanel MakeOverviewCard(params Control[] controls)
        {
            CardPanel card = new CardPanel(_theme) {
                Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(16, 11, 16, 11), Margin = new Padding(0, 0, 0, 8)
            };
            TableLayoutPanel body = new TableLayoutPanel { Dock = DockStyle.Top, AutoSize = true, ColumnCount = 1 };
            body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            card.Controls.Add(body);
            foreach (Control control in controls) body.Controls.Add(control);
            return card;
        }

        private Label MakeCardTitle(string text)
        {
            Label lbl = new Label();
            lbl.Dock = DockStyle.Top;
            lbl.AutoSize = true;
            lbl.Font = _fonts.CardTitle;
            lbl.Text = text;
            _cardTitleLabels.Add(lbl);
            return lbl;
        }

        private Label MakeFieldLabel(string text)
        {
            Label lbl = new Label();
            lbl.AutoSize = true;
            lbl.Anchor = AnchorStyles.Left;
            lbl.Font = _fonts.Body;
            lbl.Text = text;
            _fieldLabels.Add(lbl);
            return lbl;
        }

        private void AddPresetChip(FlowLayoutPanel row, string title, string endpoint)
        {
            FluentButton chip = new FluentButton(title, ButtonVariant.Chip, _theme, _fonts);
            chip.Height = 28;
            chip.CornerRadius = 14;
            chip.Padding = new Padding(12, 3, 12, 3);
            chip.Font = _fonts.Small;
            chip.UpdatePreferredWidth();
            chip.Margin = new Padding(0, 2, 8, 2);
            chip.Click += delegate { ApplyPreset(endpoint); };
            _presetChips.Add(chip);
            _presetEndpoints.Add(endpoint);
            row.Controls.Add(chip);
        }

        // 点击预设仅把地址与端口填入输入框，不改写配置也不立即生效；需用户点击“保存并刷新重加载”才会应用。
        private void ApplyPreset(string ep)
        {
            string h;
            int p;
            if (ConfigHelper.TrySplitEndpoint(ep, out h, out p))
            {
                _hostBox.Text = h;
                _portBox.Text = p.ToString();
                if (EndpointEdited)
                    _footerStatus.Text = "已填入 " + ep + "（尚未生效，可先探测或点击“保存并刷新重加载”应用）";
                else if (_jsonEditor.Text == _savedText)
                    _footerStatus.Text = "已恢复当前生效出口 (" + ep + ")";
                UpdateDirtyIndicator();
            }
        }

        private void OnEndpointTextChanged(object sender, EventArgs e)
        {
            if (EndpointEdited)
            {
                string h;
                int p;
                if (TryReadEndpointInput(_hostBox.Text, _portBox.Text, out h, out p))
                    _footerStatus.Text = "待应用出口: " + h + ":" + p + "（尚未生效，点击“保存并刷新重加载”应用）";
                else
                    _footerStatus.Text = "代理地址或端口格式待修正（尚未生效）";
            }
            else if (_jsonEditor.Text == _savedText && _footerStatus.Text.IndexOf("尚未生效", StringComparison.Ordinal) >= 0)
            {
                _footerStatus.Text = "当前无未保存修改";
            }
            UpdateDirtyIndicator();
        }

        // 仅标注当前实际生效的磁盘上游，避免用户点击其他预设时误以为已切换生效。
        private void UpdatePresetChipStates()
        {
            for (int i = 0; i < _presetChips.Count; i++)
            {
                bool active = string.Equals(_liveEndpoint, _presetEndpoints[i], StringComparison.OrdinalIgnoreCase);
                _presetChips[i].Variant = active ? ButtonVariant.ChipActive : ButtonVariant.Chip;
            }
        }

        private void SelectPage(int index)
        {
            if (_activePage == 3 && index != 3) RefreshAfterJsonEdit();
            else if (_activePage != 3 && index == 3 && EndpointEdited) SyncEndpointBoxesIntoEditor(false);

            _activePage = index;
            _overviewPage.Visible = (index == 0);
            _appsPage.Visible = (index == 1);
            _excludesPage.Visible = (index == 2);
            _jsonPage.Visible = (index == 3);
            _routesPage.Visible = (index == 4);
            _sessionsPage.Visible = (index == 5);

            _navOverview.Selected = (index == 0);
            _navApps.Selected = (index == 1);
            _navExcludes.Selected = (index == 2);
            _navJson.Selected = (index == 3);
            _navRoutes.Selected = (index == 4);
            _navSessions.Selected = (index == 5);

            if (index == 0)
            {
                _pageTitle.Text = "概览与上游";
                _pageSubtitle.Text = "配置上游与探测连通性";
            }
            else if (index == 1)
            {
                _pageTitle.Text = "代理程序";
                _pageSubtitle.Text = "列表中的程序及其子进程将透明走默认代理；启动壳是 xq_wintun 会话入口，不可移除";
            }
            else if (index == 2)
            {
                _pageTitle.Text = "排除列表";
                _pageSubtitle.Text = "列表中的程序及其子进程始终直连（按进程名或路径匹配，避免代理客户端回环）";
            }
            else if (index == 3)
            {
                _pageTitle.Text = "高级 JSON";
                _pageSubtitle.Text = "直接编辑完整 app-config.json 原文（含多路槽位、日志级别、DNS 等字段）";
            }
            else
            {
                if (index == 4)
                {
                    _pageTitle.Text = "多路路由";
                    _pageSubtitle.Text = "热切换路由节点并核对各槽位出口";
                    _verifySummary.Visible = true;
                    if (!_routesLoadedOnce)
                    {
                        _routesLoadedOnce = true;
                        RefreshRoutesAsync(false);
                    }
                }
                else
                {
                    _pageTitle.Text = "活跃会话";
                    _pageSubtitle.Text = "查看当前 [TUN] 槽位中的进程树（只读）";
                }
            }
            UpdateSessionTimer();
        }

        private void OnSystemPreferenceChanged(object sender, UserPreferenceChangedEventArgs e)
        {
            if (IsDisposed || !IsHandleCreated) return;
            try
            {
                BeginInvoke(new MethodInvoker(delegate
                {
                    if (IsDisposed) return;
                    bool dark = UiTheme.IsSystemDarkMode();
                    if (dark != _theme.IsDark)
                    {
                        _theme = dark ? UiTheme.CreateDark() : UiTheme.CreateLight();
                        ApplyTheme(_theme);
                    }
                }));
            }
            catch { }
        }

        private void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            BackColor = theme.CanvasBg;
            ForeColor = theme.TextPrimary;
            UiTheme.ApplyWindowChrome(this, theme);

            _sidebar.BackColor = theme.SidebarBg;
            _brandBox.BackColor = theme.SidebarBg;
            _serviceCard.BackColor = theme.SidebarBg;
            _sidebarDivider.BackColor = theme.Border;
            _contentRoot.BackColor = theme.CanvasBg;
            _pageHost.BackColor = theme.CanvasBg;
            _overviewPage.BackColor = theme.CanvasBg;
            _appsPage.BackColor = theme.CanvasBg;
            _excludesPage.BackColor = theme.CanvasBg;
            _jsonPage.BackColor = theme.CanvasBg;
            _routesPage.BackColor = theme.CanvasBg;
            _footerBar.BackColor = theme.FooterBg;
            _dirtyIndicator.BackColor = theme.FooterBg;
            _footerDivider.BackColor = theme.Border;

            _pageTitle.ForeColor = theme.TextPrimary;
            _pageSubtitle.ForeColor = theme.TextSecondary;
            _sidePathLabel.ForeColor = theme.TextMuted;
            _footerStatus.ForeColor = theme.TextSecondary;
            _probeDetailLabel.ForeColor = theme.TextSecondary;
            _summaryLabel.ForeColor = theme.TextSecondary;
            _jsonHintLabel.ForeColor = theme.TextSecondary;

            foreach (Label lbl in _cardTitleLabels) lbl.ForeColor = theme.TextPrimary;
            foreach (Label lbl in _fieldLabels) lbl.ForeColor = theme.TextSecondary;

            _navOverview.ApplyTheme(theme);
            _navApps.ApplyTheme(theme);
            _navExcludes.ApplyTheme(theme);
            _navJson.ApplyTheme(theme);
            _navRoutes.ApplyTheme(theme);
            _navSessions.ApplyTheme(theme);
            _sideOpenDirBtn.ApplyTheme(theme);

            _upstreamCard.ApplyTheme(theme);
            _probeCard.ApplyTheme(theme);
            _sessionsCard.ApplyTheme(theme);
            _verifyBtn.ApplyTheme(theme);
            _copyVerifyBtn.ApplyTheme(theme);
            _sessionList.ApplyTheme(theme);
            _trayWarning.ForeColor = theme.WarningFg;
            _verifySummary.ForeColor = _verifyReport != null && _verifyReport.Error != null ? theme.DangerFg : theme.TextSecondary;
            _sessionStatus.ForeColor = theme.TextSecondary;
            _summaryCard.ApplyTheme(theme);
            _appsCard.ApplyTheme(theme);
            _excludesCard.ApplyTheme(theme);
            _jsonCard.ApplyTheme(theme);
            _routesHeaderCard.ApplyTheme(theme);
            _routesListCard.ApplyTheme(theme);
            _routesActionCard.ApplyTheme(theme);
            _sessionsPage.BackColor = theme.CanvasBg;
            _sessionTree.BackColor = theme.Card;
            _sessionTree.ForeColor = theme.TextPrimary;
            _routeStatusLabel.ForeColor = theme.TextSecondary;
            _routeRefreshBtn.ApplyTheme(theme);
            _routeSubRefreshBtn.ApplyTheme(theme);
            _routePingAllBtn.ApplyTheme(theme);
            _routeSyncPfBtn.ApplyTheme(theme);
            _routeListView.ApplyTheme(theme);
            UpdateRouteColumnWidths();
            _routeFilterBox.ApplyTheme(theme);
            _routeAliasBox.ApplyTheme(theme);
            _routeNodeCombo.BackColor = theme.InputBg;
            _routeNodeCombo.ForeColor = theme.TextPrimary;
            _routeRegionCombo.BackColor = theme.InputBg;
            _routeRegionCombo.ForeColor = theme.TextPrimary;
            _routeSwitchBtn.ApplyTheme(theme);
            _routeOpenShellBtn.ApplyTheme(theme);
            _routeSaveAliasBtn.ApplyTheme(theme);

            _hostBox.ApplyTheme(theme);
            _portBox.ApplyTheme(theme);
            _probeBtn.ApplyTheme(theme);
            foreach (FluentButton chip in _presetChips) chip.ApplyTheme(theme);
            _metricTcp.ApplyTheme(theme);
            _metricUdp.ApplyTheme(theme);
            _metricHttp.ApplyTheme(theme);
            _metricIp.ApplyTheme(theme);
            _openShellBtn.ApplyTheme(theme);
            _openShellUsBtn.ApplyTheme(theme);
            _openShellSgBtn.ApplyTheme(theme);
            _toggleServiceBtn.ApplyTheme(theme);
            _openOfficialBtn.ApplyTheme(theme);

            _appPanel.ApplyTheme(theme);
            _excludePanel.ApplyTheme(theme);

            _formatJsonBtn.ApplyTheme(theme);
            _validateBtn.ApplyTheme(theme);
            _jsonEditorFrame.BackColor = theme.CodeBg;
            _jsonEditor.BackColor = theme.CodeBg;
            _jsonEditor.ForeColor = theme.TextPrimary;
            UiTheme.ApplyScrollTheme(_jsonEditor, theme);
            UiTheme.ApplyScrollTheme(_overviewPage, theme);

            _reloadDiskBtn.ApplyTheme(theme);
            _restartOnlyBtn.ApplyTheme(theme);
            _saveReloadBtn.ApplyTheme(theme);

            _brandBox.Invalidate();
            _serviceCard.Invalidate();
            _dirtyIndicator.Invalidate();
            _jsonEditorFrame.Invalidate();
        }

        private void OnPaintBrandHeader(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(_brandBox);
            using (SolidBrush bg = new SolidBrush(_theme.SidebarBg)) g.FillRectangle(bg, _brandBox.ClientRectangle);

            float badgeSize = 38f * s;
            float badgeTop = Math.Max(4f, (_brandBox.Height - badgeSize) / 2f);
            GdiHelper.DrawBrandBadge(g, new RectangleF(6f * s, badgeTop, badgeSize, badgeSize), 9f * s);
            int textLeft = (int)Math.Round(54 * s);
            int textWidth = Math.Max(20, _brandBox.Width - textLeft - (int)Math.Round(4 * s));
            TextRenderer.DrawText(g, "xq_wintun", _fonts.Brand, new Rectangle(textLeft, (int)Math.Round(7 * s), textWidth, (int)Math.Round(22 * s)), _theme.TextPrimary,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
            TextRenderer.DrawText(g, "ProxiFyre TUN", _fonts.Caption, new Rectangle(textLeft, (int)Math.Round(29 * s), textWidth, (int)Math.Round(18 * s)), _theme.TextMuted,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
        }

        private void OnPaintServiceCard(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(_serviceCard);
            using (SolidBrush bg = new SolidBrush(_theme.SidebarBg)) g.FillRectangle(bg, _serviceCard.ClientRectangle);

            float pad = 4f * s;
            RectangleF rect = new RectangleF(pad, pad, _serviceCard.Width - pad * 2f - 1f, _serviceCard.Height - pad * 2f - 1f);
            bool healthy = _serviceRunning && !_serviceConfigStale && !_trackingLost;
            Color fillCol = healthy ? _theme.SuccessBg : _theme.WarningBg;
            Color accentCol = healthy ? _theme.SuccessFg : _theme.WarningFg;
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, 9f * s))
            using (SolidBrush fill = new SolidBrush(fillCol))
            using (Pen border = new Pen(Color.FromArgb(70, accentCol), 1f))
            {
                g.FillPath(fill, path);
                g.DrawPath(border, path);
            }

            int dotSize = Math.Max(7, (int)Math.Round(8 * s));
            using (SolidBrush dot = new SolidBrush(accentCol))
                g.FillEllipse(dot, (int)Math.Round(16 * s), (int)Math.Round(17 * s), dotSize, dotSize);

            string title = !_serviceRunning ? "服务已停止" : _trackingLost ? "子进程跟踪中断" : (_serviceConfigStale ? "配置待重载" : "服务运行中");
            string sub = !_serviceRunning ? "点击“启动服务”或保存重载" : _trackingLost ? "新子进程直连 · 点重启恢复" : (_serviceConfigStale ? "磁盘已更改 · 点重启生效" : _liveEndpoint);
            int titleLeft = (int)Math.Round(29 * s);
            TextRenderer.DrawText(g, title, _fonts.BodyBold, new Rectangle(titleLeft, (int)Math.Round(11 * s), Math.Max(20, _serviceCard.Width - titleLeft - (int)Math.Round(11 * s)), (int)Math.Round(20 * s)), accentCol,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
            int subLeft = (int)Math.Round(15 * s);
            TextRenderer.DrawText(g, sub, _fonts.Caption, new Rectangle(subLeft, (int)Math.Round(33 * s), Math.Max(20, _serviceCard.Width - subLeft - (int)Math.Round(11 * s)), (int)Math.Round(20 * s)), accentCol,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
        }

        private void OnPaintEditorFrame(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float s = GdiHelper.GetDpiScale(_jsonEditorFrame);
            using (SolidBrush clear = new SolidBrush(_theme.Card)) g.FillRectangle(clear, _jsonEditorFrame.ClientRectangle);
            RectangleF rect = new RectangleF(0.5f, 0.5f, _jsonEditorFrame.Width - 1.5f, _jsonEditorFrame.Height - 1.5f);
            using (GraphicsPath path = GdiHelper.CreateRoundRect(rect, 7f * s))
            using (SolidBrush fill = new SolidBrush(_theme.CodeBg))
            using (Pen border = new Pen(_theme.Border, 1f))
            {
                g.FillPath(fill, path);
                g.DrawPath(border, path);
            }
        }

        private void OnPaintDirtyDot(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float s = GdiHelper.GetDpiScale(_dirtyIndicator);
            bool dirty = HasUnsavedChanges(_jsonEditor.Text, _savedText, EndpointEdited);
            Color c = dirty ? _theme.WarningFg : _theme.SuccessFg;
            int d = Math.Min(_dirtyIndicator.Width - 2, Math.Max(7, (int)Math.Round(8 * s)));
            int ox = Math.Max(0, (_dirtyIndicator.Width - d) / 2);
            int oy = Math.Max(0, (_dirtyIndicator.Height - d) / 2);
            using (SolidBrush br = new SolidBrush(c))
                g.FillEllipse(br, ox, oy, d, d);
        }

        private void UpdateDirtyIndicator()
        {
            _dirtyIndicator.Invalidate();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                SystemEvents.UserPreferenceChanged -= OnSystemPreferenceChanged;
                _sessionTimer.Dispose();
                _copyTimer.Dispose();
                _toolTip.Dispose();
                _icons.Dispose();
                _fonts.Dispose();
                if (Icon != null) Icon.Dispose();
            }
            base.Dispose(disposing);
        }

        private bool EndpointEdited
        {
            get { return _hostBox.Text != _syncedHost || _portBox.Text != _syncedPort; }
        }

        public static bool HasUnsavedChanges(string json, string savedJson, bool endpointEdited)
        {
            return endpointEdited || json != savedJson;
        }

        private bool ConfirmDiscard(string action)
        {
            if (_ctx == null) return PromptDiscard(action);
            return _ctx.ConfirmFormDiscard(delegate { return PromptDiscard(action); });
        }

        internal bool PromptDiscard(string action)
        {
            if (!HasUnsavedChanges(_jsonEditor.Text, _savedText, EndpointEdited)) return true;
            return MessageBox.Show(this, action + "将丢弃未保存的修改，是否继续？", "xq_wintun",
                MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }

        private void OnFormClosingConfirm(object sender, FormClosingEventArgs e)
        {
            if (e.CloseReason == CloseReason.UserClosing)
            {
                if (_elevatedBusy || (_ctx != null && _ctx.IsElevatedOpBusy()))
                {
                    e.Cancel = true;
                    ShowWaitStatus("管理员操作尚未完成，请稍后关闭窗口。可从托盘菜单选择仅退出托盘。");
                    return;
                }
                if (!ConfirmDiscard("关闭窗口"))
                    e.Cancel = true;
            }
        }

        internal void ShowWaitStatus(string message)
        {
            _footerStatus.Text = message;
        }

        public void UpdateServiceStatusBanner(bool running, string endpoint, bool configStale = false)
        {
            string nextEp = string.IsNullOrEmpty(endpoint) ? _liveEndpoint : endpoint;
            bool nextStale = running && configStale;
            bool nextLost = running && _ctx != null && _ctx.TrackingLost;
            if (_serviceBannerInitialized && running == _serviceRunning && nextStale == _serviceConfigStale &&
                nextLost == _trackingLost && string.Equals(nextEp, _liveEndpoint, StringComparison.Ordinal))
                return;
            _serviceBannerInitialized = true;
            _serviceRunning = running;
            _serviceConfigStale = nextStale;
            _trackingLost = nextLost;
            _liveEndpoint = nextEp;
            _toggleServiceBtn.Text = running ? "停止服务" : "启动服务";
            _toggleServiceBtn.Variant = running ? ButtonVariant.Danger : ButtonVariant.Primary;
            UpdatePresetChipStates();
            _serviceCard.Invalidate();
        }

        private bool TryBeginFormElevatedOp()
        {
            if (_elevatedBusy) return false;
            if (_ctx != null && !_ctx.TryAcquireElevatedOp()) return false;
            _elevatedBusy = true;
            SetElevatedButtonsEnabled(false);
            if (_ctx != null) _ctx.BeginServiceOperation();
            return true;
        }

        private void EndFormElevatedOp(bool clearExpectedStopOnRunning = true)
        {
            _elevatedBusy = false;
            if (_ctx != null)
            {
                _ctx.ReleaseElevatedOp();
                _ctx.EndServiceOperation(clearExpectedStopOnRunning);
            }
            else
            {
                ConfigHelper.InvalidateServiceCache();
            }
            if (!IsDisposed) SetElevatedButtonsEnabled(true);
        }

        private void NotifyStillRunning()
        {
            if (_ctx != null) _ctx.NotifyStillRunning();
        }

        private void PostElevatedCompletion(MethodInvoker finish)
        {
            if (_ctx != null)
            {
                _ctx.PostElevatedCompletion(finish);
                return;
            }
            try { BeginInvoke(finish); }
            catch (InvalidOperationException) { _elevatedBusy = false; }
        }

        private void SetElevatedButtonsEnabled(bool enabled)
        {
            _toggleServiceBtn.Enabled = enabled;
            _reloadDiskBtn.Enabled = enabled;
            _restartOnlyBtn.Enabled = enabled;
            _saveReloadBtn.Enabled = enabled;
            _openShellBtn.Enabled = enabled;
            _openShellUsBtn.Enabled = enabled;
            _openShellSgBtn.Enabled = enabled;
            _routeOpenShellBtn.Enabled = enabled;
            if (!_routesBusy)
            {
                _routeSyncPfBtn.Enabled = enabled && !_routesConfigCorrupt;
            }
        }

        private void OnToggleService(object sender, EventArgs e)
        {
            if (!TryBeginFormElevatedOp()) return;
            bool stopping = _serviceRunning;
            if (stopping && _ctx != null) _ctx.MarkExpectedStop();
            _footerStatus.Text = stopping ? "正在停止 ProxiFyreService ..." : "正在启动 ProxiFyreService ...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                string err = null;
                bool ok = false;
                try
                {
                    ok = stopping
                        ? ConfigHelper.StopServiceElevated(NotifyStillRunning, out err)
                        : ConfigHelper.StartServiceElevated(NotifyStillRunning, out err);
                }
                catch (Exception ex)
                {
                    err = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    EndFormElevatedOp(clearExpectedStopOnRunning: !(stopping && ok));
                    if (IsDisposed) return;
                    if (ok)
                    {
                        bool nowUp = Program.IsServiceRunning();
                        UpdateServiceStatusBanner(nowUp, _liveEndpoint, nowUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                        _footerStatus.Text = string.Format("ProxiFyreService 已{0} ({1})", stopping ? "停止" : "启动", DateTime.Now.ToString("HH:mm:ss"));
                    }
                    else if (!string.IsNullOrEmpty(err))
                    {
                        _footerStatus.Text = stopping ? "停止服务失败" : "启动服务失败";
                        MessageBox.Show(this, (stopping ? "停止" : "启动") + "服务失败:\n" + err, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    else
                    {
                        _footerStatus.Text = "已取消 UAC 授权，未做更改";
                    }
                };
                PostElevatedCompletion(finish);
            });
        }

        private void OpenConfigFolder()
        {
            try
            {
                if (File.Exists(Program.ConfigPath))
                    Process.Start("explorer.exe", "/select,\"" + Program.ConfigPath + "\"");
                else
                {
                    string dir = Path.GetDirectoryName(Program.ConfigPath);
                    if (Directory.Exists(dir)) Process.Start("explorer.exe", "\"" + dir + "\"");
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "无法打开配置目录: " + ex.Message, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void OpenOfficialUi()
        {
            if (!File.Exists(Program.OfficialUiPath))
            {
                MessageBox.Show(this, "未找到 ProxiFyreUI.exe: " + Program.OfficialUiPath, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(Program.OfficialUiPath);
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "无法启动 ProxiFyreUI: " + ex.Message, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void LoadConfigFromDisk()
        {
            try
            {
                if (!File.Exists(Program.ConfigPath))
                {
                    _loadedDiskHash = "MISSING";
                    if (_jsonEditor.Text.Length == 0 && !EndpointEdited) RefreshVisualFromJson();
                    _footerStatus.Text = "未找到配置文件: " + Program.ConfigPath;
                    UpdateDirtyIndicator();
                    return;
                }
                byte[] rawBytes = File.ReadAllBytes(Program.ConfigPath);
                _loadedDiskHash = ConfigHelper.ComputeSha256Hex(rawBytes);
                string raw = Encoding.UTF8.GetString(rawBytes);
                if (raw.Length > 0 && raw[0] == '\uFEFF') raw = raw.Substring(1);
                _jsonEditor.Text = raw.Replace("\r\n", "\n").Replace("\n", "\r\n");
                _savedText = _jsonEditor.Text;
                string status = "已加载磁盘配置 (" + DateTime.Now.ToString("HH:mm:ss") + ")";

                // 规则里缺启动壳时 xq_wintun 的会话不会被代理，读入时直接补上
                string withLauncher;
                string error;
                if (ConfigHelper.TryAddAppToFirstRule(_jsonEditor.Text, Program.GetLauncherPath(), out withLauncher, out error) &&
                    !string.Equals(withLauncher, _jsonEditor.Text, StringComparison.Ordinal))
                {
                    _jsonEditor.Text = withLauncher;
                    status = "已自动补上启动壳（未保存）";
                }
                RefreshVisualFromJson();
                _jsonHintLabel.ForeColor = _theme.TextSecondary;
                _jsonHintLabel.Text = DefaultJsonHint;
                _footerStatus.Text = status;
                UpdateDirtyIndicator();
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "读取 app-config.json 失败:\n" + ex.Message, "读取失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void RefreshAfterJsonEdit()
        {
            if (_jsonEditor.Text != _visualText) RefreshVisualFromJson();
        }

        private void RefreshVisualFromJson(bool updateEndpoint = true)
        {
            List<string> apps;
            List<string> excludes;
            string error;
            if (ConfigHelper.TryReadEntryLists(_jsonEditor.Text, out apps, out excludes, out error))
            {
                _appPanel.SetEntries(apps, Program.GetLauncherPath());
                _excludePanel.SetEntries(excludes, null);
                _navApps.Badge = apps.Count.ToString();
                _navExcludes.Badge = excludes.Count.ToString();
                RoutesConfig rc = MihomoApiClient.LoadRoutesConfig();
                _navRoutes.Badge = rc.Routes.Count.ToString();
                _summaryLabel.Text = string.Format("默认代理程序 {0} 项  ·  排除 {1} 项  ·  路由槽位 {2} 个  ·  地址族: 仅 IPv4", apps.Count, excludes.Count, rc.Routes.Count);
            }
            else
            {
                string message = "当前配置无法按列表显示: " + error;
                _appPanel.SetError(message);
                _excludePanel.SetError(message);
                _navApps.Badge = "!";
                _navExcludes.Badge = "!";
                _summaryLabel.Text = "配置存在结构或语法问题，请前往「高级 JSON」页检查修正。";
            }

            _visualText = _jsonEditor.Text;
            if (!updateEndpoint)
            {
                UpdateDirtyIndicator();
                return;
            }
            string h;
            int p;
            bool valid = ConfigHelper.TrySplitEndpoint(ConfigHelper.ExtractPrimaryEndpoint(_visualText), out h, out p);
            _hostBox.Text = _syncedHost = valid ? h : string.Empty;
            _portBox.Text = _syncedPort = valid ? p.ToString() : string.Empty;
            UpdatePresetChipStates();
            UpdateDirtyIndicator();
        }

        private void EditEntries(IList<string> entries, bool excludes, bool add)
        {
            string json = _jsonEditor.Text;
            int changed = 0;
            foreach (string entry in entries)
            {
                string updated;
                string err;
                bool ok = excludes
                    ? (add ? ConfigHelper.TryAddExclude(json, entry, out updated, out err) : ConfigHelper.TryRemoveExclude(json, entry, out updated, out err))
                    : (add ? ConfigHelper.TryAddAppToFirstRule(json, entry, out updated, out err) : ConfigHelper.TryRemoveAppFromFirstRule(json, entry, out updated, out err));
                if (!ok)
                {
                    MessageBox.Show(this, (add ? "添加" : "移除") + " “" + entry + "” 失败:\n" + err, "规则配置", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    if (changed == 0) return;
                    break;
                }
                if (!string.Equals(updated, json, StringComparison.Ordinal)) changed++;
                json = updated;
            }
            if (changed > 0)
            {
                _jsonEditor.Text = json;
                RefreshVisualFromJson(false);
                _footerStatus.Text = string.Format("已{0} {1} 项（未保存）", add ? "添加" : "移除", changed);
            }
            else if (add)
                _footerStatus.Text = "所选条目已在列表中";
        }

        public static bool TryReadEndpointInput(string hostText, string portText, out string host, out int port)
        {
            return ConfigHelper.TrySplitEndpoint(hostText + ":" + portText, out host, out port);
        }

        private bool SyncEndpointBoxesIntoEditor(bool showMsgOnError)
        {
            string host;
            int port;
            if (!TryReadEndpointInput(_hostBox.Text, _portBox.Text, out host, out port))
            {
                _footerStatus.Text = "代理地址或端口无效";
                if (showMsgOnError)
                    MessageBox.Show(this, "请输入有效的 IPv4 地址或主机名，端口应为 1 到 65535 的整数。", "参数错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            if (!EndpointEdited) return true;

            string newEp = host + ":" + port.ToString();
            if (host == _syncedHost && port.ToString() == _syncedPort)
            {
                _portBox.Text = _syncedPort;
                return true;
            }
            string updated;
            string err;
            if (!ConfigHelper.TryReplacePrimaryEndpoint(_jsonEditor.Text, newEp, out updated, out err))
            {
                _footerStatus.Text = "出口未同步，请检查高级 JSON 页配置";
                if (showMsgOnError)
                    MessageBox.Show(this, "无法更新规则配置，请先到“高级 JSON”页修正。\n" + err, "配置错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            _jsonEditor.Text = updated;
            _visualText = _jsonEditor.Text;
            _syncedHost = host;
            _portBox.Text = _syncedPort = port.ToString();
            _footerStatus.Text = "代理出口已同步至高级 JSON: " + newEp + "（尚未保存生效）";
            UpdateDirtyIndicator();
            return true;
        }

        private void ShowOverviewRows(ModernListView list, IEnumerable<string[]> rows)
        {
            list.BeginUpdate();
            try
            {
                list.Items.Clear();
                foreach (string[] row in rows)
                    list.Items.Add(new ListViewItem(row) { ToolTipText = string.Join("  ", row) });
                list.Height = GdiHelper.Scale(this, 48 + 36 * Math.Min(7, list.Items.Count));
                list.Visible = list.Items.Count > 0;
            }
            finally { list.EndUpdate(); }
        }

        private void UpdateSessionTimer()
        {
            if (IsDisposed || Disposing) return;
            bool active = Visible && WindowState != FormWindowState.Minimized && _sessionsPage.Visible;
            if (active == _sessionTimer.Enabled) return;
            _sessionGeneration++;
            _sessionTimer.Enabled = active;
            if (active) RefreshSessions();
        }

        private void RefreshSessions()
        {
            if (_sessionBusy || !_sessionTimer.Enabled) return;
            _sessionBusy = true;
            int generation = _sessionGeneration;
            ThreadPool.QueueUserWorkItem(delegate
            {
                List<SessionRow> rows = new List<SessionRow>();
                bool trayInside = false;
                string error = null;
                try { rows = SessionDashboard.Capture(out trayInside); }
                catch (Exception ex) { error = "读取进程快照失败。" + ex.Message; }
                if (IsDisposed || !IsHandleCreated)
                {
                    _sessionBusy = false;
                    return;
                }
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        _sessionBusy = false;
                        if (IsDisposed || !_sessionTimer.Enabled) return;
                        if (_sessionGeneration != generation) { RefreshSessions(); return; }
                        int previousPid = _selectedSessionPid;
                        _sessionStatus.Text = error ?? "当前没有活跃的 [TUN] 会话。";
                        _sessionStatus.Visible = rows.Count == 0;
                        ShowOverviewRows(_sessionList, rows.Select(r => new[] {
                            r.Label, r.Port > 0 ? r.Port.ToString() : "—", r.Pid.ToString(), r.Duration,
                            string.IsNullOrEmpty(r.Programs) ? "—" : r.Programs, r.Descendants.ToString()
                        }));
                        ListViewItem selected = _sessionList.Items.Cast<ListViewItem>()
                            .FirstOrDefault(item => item.SubItems.Count > 2 && item.SubItems[2].Text == previousPid.ToString());
                        if (selected == null && _sessionList.Items.Count > 0) selected = _sessionList.Items[0];
                        if (selected != null)
                        {
                            selected.Selected = true;
                            int pid;
                            if (int.TryParse(selected.SubItems[2].Text, out pid)) _selectedSessionPid = pid;
                        }
                        else _selectedSessionPid = 0;
                        RenderSelectedSessionTree();
                    }));
                }
                catch (InvalidOperationException) { _sessionBusy = false; }
            });
        }

        private void RenderSelectedSessionTree()
        {
            if (_selectedSessionPid <= 0)
            {
                SetSessionTreeText("当前没有活跃的 [TUN] 会话。");
                return;
            }
            List<SessionTreeNode> tree = SessionDashboard.GetLastProcessTree(_selectedSessionPid);
            if (tree.Count == 0)
            {
                SetSessionTreeText("所选会话已结束，等待下一次刷新。");
                return;
            }
            SetSessionTreeText(string.Join(Environment.NewLine, tree.Select(n => new string(' ', n.Depth * 2) +
                (n.IsLauncher && n.Depth > 0 ? "[会话] " : "") + n.Name + "  PID " + n.Pid + "  " +
                (n.StartedUtc == DateTime.MinValue ? "—" : n.StartedUtc.ToLocalTime().ToString("HH:mm:ss")))));
        }

        private void SetSessionTreeText(string text)
        {
            if (!string.Equals(_sessionTree.Text, text, StringComparison.Ordinal)) _sessionTree.Text = text;
        }

        private void OnVerifyClicked(object sender, EventArgs e)
        {
            // 关闭再打开窗口也只允许一个自检，释放执行权不依赖界面回调。
            if (Interlocked.CompareExchange(ref _verifyRunning, 1, 0) != 0)
            {
                _verifySummary.Text = "上次自检尚未结束，请稍后重试。";
                return;
            }
            _verifyBtn.Enabled = _copyVerifyBtn.Enabled = false;
            foreach (int port in _routeRechecks.Where(p => p.Value.Status != "复查中").Select(p => p.Key).ToList())
                _routeRechecks.Remove(port);
            _verifyReport = null;
            _verifySummary.ForeColor = _theme.TextSecondary;
            _verifySummary.Text = "正在比较各路由的公网出口…";
            _trayWarning.Visible = false;
            ThreadPool.QueueUserWorkItem(delegate
            {
                VerifyReport report;
                try { report = VerifyReport.Run(Program.FindPwsh(), Program.GetControlScriptPath()); }
                catch (Exception ex) { report = new VerifyReport { Error = "端到端自检失败。" + VerifyReport.Mask(ex.Message) }; }
                finally { Interlocked.Exchange(ref _verifyRunning, 0); }
                if (IsDisposed || !IsHandleCreated) return;
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) return;
                        _verifyBtn.Enabled = true;
                        ApplyVerifyReportToUi(report, null, false);
                        StartNextPendingRecheck();
                    }));
                }
                catch (InvalidOperationException) { }
            });
        }

        private void ApplyVerifyReportToUi(VerifyReport report, string summaryOverride, bool dangerOverride)
        {
            if (report == null) return;
            _verifyReport = report;
            foreach (KeyValuePair<int, RouteRecheckState> pending in _routeRechecks)
                if (pending.Value.Status == "复查中")
                    RouteVerifyMapper.RemoveTarget(report.Results, pending.Value.Name, pending.Key);
            report.RebuildRows();
            _verifyTimestamp = DateTime.Now;
            _verifySummary.Visible = true;
            _verifySummary.ForeColor = dangerOverride || report.Error != null ? _theme.DangerFg : _theme.TextSecondary;
            _verifySummary.Text = summaryOverride ?? report.Error ?? RouteVerifyMapper.BuildSummary(report.Results, _verifyTimestamp);
            _showTrayWarning = report.Error == null && report.InSession;
            _trayWarning.Visible = _showTrayWarning;
            UpdateRoutesHeaderLayout();
            _copyVerifyBtn.Enabled = report.Rows.Count > 0;
            VerifyReport.TargetResult main = report.Results.FirstOrDefault(r => r != null &&
                string.Equals(r.Name, "main", StringComparison.OrdinalIgnoreCase));
            _toolTip.SetToolTip(_verifySummary, BuildTargetTooltip(main));
            RefreshRoutesVerifyColumns();
        }

        private string BuildTargetTooltip(VerifyReport.TargetResult target)
        {
            if (target == null) return string.Empty;
            string upstream = string.IsNullOrEmpty(target.UpstreamIp) ? "—" : VerifyReport.Mask(target.UpstreamIp);
            string tun = string.IsNullOrEmpty(target.TunIp) ? "—" : VerifyReport.Mask(target.TunIp);
            string note = VerifyReport.Mask(target.Note);
            return "上游出口 " + upstream + "  [TUN] 出口 " + tun +
                "\n端到端 " + (target.EndToEnd ?? "—") + "，国家 " + (target.CountryCheck ?? "—") +
                (string.IsNullOrEmpty(note) ? "" : "\n" + note);
        }

        private void RefreshRoutesVerifyColumns()
        {
            List<RouteVerifyRow> mapped = RouteVerifyMapper.Map(_routesConfig == null ? null : _routesConfig.Routes,
                _verifyReport == null ? null : _verifyReport.Results);
            foreach (ListViewItem item in _routeListView.Items)
            {
                int port;
                if (!int.TryParse(item.SubItems[1].Text, out port)) continue;
                RouteVerifyRow row = mapped.FirstOrDefault(x => x.Route != null && x.Route.Port == port);
                ApplyRouteVerifyToItem(item, row);
            }
        }

        private void ApplyRouteVerifyToItem(ListViewItem item, RouteVerifyRow row)
        {
            if (item == null || item.SubItems.Count < 9) return;
            item.SubItems[7].Text = row == null ? "—" : row.Country;
            item.SubItems[8].Text = row == null ? "—" : row.Status;
            item.ToolTipText = string.Empty;
            int port;
            if (int.TryParse(item.SubItems[1].Text, out port))
            {
                RouteRecheckState state;
                if (_routeRechecks.TryGetValue(port, out state))
                {
                    item.SubItems[8].Text = state.Status;
                    item.ToolTipText = state.Tooltip ?? string.Empty;
                    return;
                }
            }
            if (row != null && row.Result != null)
                item.ToolTipText = BuildTargetTooltip(row.Result) + "\n出口国家 " +
                    (ConfigHelper.FormatCountryLabel(row.Result.Country) ?? "—");
        }

        private void OnProbeClicked(object sender, EventArgs e)
        {
            string host;
            int port;
            if (!TryReadEndpointInput(_hostBox.Text, _portBox.Text, out host, out port))
            {
                MessageBox.Show(this, "请输入有效的 IPv4 地址或主机名，端口应为 1 到 65535 的整数。", "参数无效", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            _probeBtn.Enabled = false;
            _probeBtn.Text = "探测中...";
            _copyTimer.Stop();
            _lastEgressIp = null;
            _lastEgressCountry = null;
            _metricIp.Clickable = false;
            _toolTip.SetToolTip(_metricIp, string.Empty);
            _metricTcp.SetValue("探测中", MetricTone.Neutral);
            _metricUdp.SetValue("探测中", MetricTone.Neutral);
            _metricHttp.SetValue("探测中", MetricTone.Neutral);
            _metricIp.SetValue("探测中", MetricTone.Neutral);
            _probeDetailLabel.ForeColor = _theme.TextSecondary;
            _probeDetailLabel.Text = "正在异步探测 " + host + ":" + port + " ...";

            ThreadPool.QueueUserWorkItem(delegate
            {
                ProbeResult res;
                try
                {
                    res = ConfigHelper.ProbeSocks5AndEgress(host, port, 4000);
                }
                catch (Exception ex)
                {
                    res = new ProbeResult { Error = ex.Message };
                }
                if (IsDisposed || !IsHandleCreated) return;
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) return;
                        _probeBtn.Enabled = true;
                        _probeBtn.Text = "立即探测";
                        if (res.Socks5Tcp)
                        {
                            _metricTcp.SetValue("正常", MetricTone.Success);
                            _metricUdp.SetValue(res.UdpAssociate ? "正常" : "不支持", res.UdpAssociate ? MetricTone.Success : MetricTone.Warning);
                            _metricHttp.SetValue(res.HttpProxy ? "支持" : "纯 SOCKS5", res.HttpProxy ? MetricTone.Success : MetricTone.Neutral);
                            if (!string.IsNullOrEmpty(res.EgressIp))
                            {
                                string country = ConfigHelper.FormatCountryLabel(res.EgressCountry);
                                _lastEgressIp = res.EgressIp;
                                _lastEgressCountry = country;
                                _metricIp.Clickable = true;
                                _toolTip.SetToolTip(_metricIp, "点击复制公网出口 IP: " + res.EgressIp);
                                _metricIp.SetValue(res.EgressIp, MetricTone.Success, country);
                                string ipWithCountry = string.IsNullOrEmpty(country)
                                    ? res.EgressIp
                                    : string.Format("{0}（{1}）", res.EgressIp, country);
                                _probeDetailLabel.ForeColor = res.UdpAssociate ? _theme.SuccessFg : _theme.WarningFg;
                                _probeDetailLabel.Text = res.UdpAssociate
                                    ? string.Format("探测完成 ({0})：出口 {1}，点击右侧 IP 卡片可快速复制。", DateTime.Now.ToString("HH:mm:ss"), ipWithCountry)
                                    : string.Format("出口 {0} 连通正常，但上游不支持 UDP ASSOCIATE（裸 UDP 无法转发）。", ipWithCountry);
                            }
                            else
                            {
                                _metricIp.SetValue("未获取", MetricTone.Warning);
                                _probeDetailLabel.ForeColor = _theme.WarningFg;
                                _probeDetailLabel.Text = "公网出口 IP 未获取：" + (res.Error ?? "未知原因");
                            }
                        }
                        else
                        {
                            _metricTcp.SetValue("失败", MetricTone.Danger);
                            _metricUdp.SetValue("未通过", MetricTone.Danger);
                            _metricHttp.SetValue("未通过", MetricTone.Neutral);
                            _metricIp.SetValue("不可用", MetricTone.Danger);
                            _probeDetailLabel.ForeColor = _theme.DangerFg;
                            _probeDetailLabel.Text = "探测失败: " + (res.Error ?? "无法连接到上游代理");
                        }
                    }));
                }
                catch { }
            });
        }

        private void OnMetricIpClicked(object sender, EventArgs e)
        {
            if (string.IsNullOrEmpty(_lastEgressIp)) return;
            try
            {
                Clipboard.SetText(_lastEgressIp);
            }
            catch
            {
                return;
            }
            _metricIp.SetValue(_lastEgressIp, MetricTone.Success, "已复制");
            _footerStatus.Text = "已复制公网出口 IP: " + _lastEgressIp;
            _copyTimer.Stop();
            _copyTimer.Start();
        }

        private void OnCopyTimerTick(object sender, EventArgs e)
        {
            _copyTimer.Stop();
            if (!string.IsNullOrEmpty(_lastEgressIp))
                _metricIp.SetValue(_lastEgressIp, MetricTone.Success, _lastEgressCountry);
        }

        private void OnFormatJson(object sender, EventArgs e)
        {
            string formatted;
            string err;
            if (!ConfigHelper.TryFormatAppConfigJson(_jsonEditor.Text, out formatted, out err))
            {
                _jsonHintLabel.ForeColor = _theme.DangerFg;
                _jsonHintLabel.Text = "✕ 格式化失败: " + err;
                return;
            }
            if (!string.Equals(_jsonEditor.Text, formatted, StringComparison.Ordinal))
            {
                _jsonEditor.Text = formatted;
                RefreshAfterJsonEdit();
                _jsonHintLabel.ForeColor = _theme.SuccessFg;
                _jsonHintLabel.Text = "✓ 已按标准缩进格式化 JSON";
                _footerStatus.Text = "JSON 已格式化（未保存）";
            }
            else
            {
                _jsonHintLabel.ForeColor = _theme.SuccessFg;
                _jsonHintLabel.Text = "✓ JSON 缩进已规范";
            }
        }

        private void OnValidateOnly(object sender, EventArgs e)
        {
            string err;
            string ep;
            if (ConfigHelper.ValidateAppConfigJson(_jsonEditor.Text, out ep, out err))
            {
                _jsonHintLabel.ForeColor = _theme.SuccessFg;
                _jsonHintLabel.Text = "✓ 校验通过 · 主规则上游代理: " + ep;
                _footerStatus.Text = "JSON 配置校验通过 (" + ep + ")";
            }
            else
            {
                _jsonHintLabel.ForeColor = _theme.DangerFg;
                _jsonHintLabel.Text = "✕ 校验未通过: " + err;
                _footerStatus.Text = "JSON 配置校验未通过";
            }
        }

        private void OnRestartOnly(object sender, EventArgs e)
        {
            if (!TryBeginFormElevatedOp()) return;
            _footerStatus.Text = "正在重启 ProxiFyreService ...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                string err = null;
                bool ok = false;
                try
                {
                    ok = ConfigHelper.RestartServiceElevated(NotifyStillRunning, out err);
                }
                catch (Exception ex)
                {
                    err = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    EndFormElevatedOp();
                    if (IsDisposed) return;
                    if (ok)
                    {
                        bool nowUp = Program.IsServiceRunning();
                        UpdateServiceStatusBanner(nowUp, ConfigHelper.ExtractPrimaryEndpoint(_savedText), nowUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                        _footerStatus.Text = "服务已重启重载 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
                    }
                    else if (!string.IsNullOrEmpty(err))
                    {
                        bool nowUp = Program.IsServiceRunning();
                        UpdateServiceStatusBanner(nowUp, ConfigHelper.ExtractPrimaryEndpoint(_savedText), nowUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                        _footerStatus.Text = "重启失败";
                        MessageBox.Show(this, "重启服务失败:\n" + err, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    else
                    {
                        _footerStatus.Text = "已取消 UAC 授权，未做更改";
                    }
                };
                PostElevatedCompletion(finish);
            });
        }

        private void RefreshRoutesAsync(bool showToast)
        {
            if (_routesBusy) return;
            _routesBusy = true;
            SetRoutesButtonsEnabled(false);
            _routeStatusLabel.Text = "正在从 Clash Verge / Mihomo 获取多路路由状态...";
            string baseLauncher = Program.GetLauncherPath();

            ThreadPool.QueueUserWorkItem(delegate
            {
                string diskJson = "";
                RoutesConfig rcfg = null;
                string routesErr = null;
                bool routesValid = false;
                MihomoControllerInfo ctrl = null;
                Dictionary<string, MihomoProxyInfo> snap = new Dictionary<string, MihomoProxyInfo>(StringComparer.OrdinalIgnoreCase);
                string err = null;
                bool ok = false;
                try
                {
                    if (File.Exists(Program.ConfigPath))
                        diskJson = File.ReadAllText(Program.ConfigPath, Encoding.UTF8);
                }
                catch { }
                try
                {
                    routesValid = MihomoApiClient.TryLoadRoutesConfig(MihomoApiClient.GetRoutesFilePath(), out rcfg, out routesErr);
                    if (!routesValid || rcfg == null)
                    {
                        rcfg = MihomoApiClient.GetDefaultRoutesConfig();
                    }
                    ctrl = MihomoApiClient.ResolveController(rcfg);
                    ok = ctrl != null && MihomoApiClient.GetProxiesSnapshot(ctrl, out snap, out err);
                    if (ctrl == null) err = "未发现 Clash Verge / Mihomo 控制接口";
                }
                catch (Exception ex)
                {
                    if (rcfg == null) rcfg = MihomoApiClient.GetDefaultRoutesConfig();
                    err = ex.Message;
                    ok = false;
                }

                if (IsDisposed || !IsHandleCreated) { _routesBusy = false; return; }
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) { _routesBusy = false; return; }
                        _routesBusy = false;
                        _routesConfigCorrupt = !routesValid;
                        SetRoutesButtonsEnabled(true);
                        _routesConfig = rcfg;
                        _mihomoSnapshot = snap;
                        _navRoutes.Badge = rcfg.Routes.Count.ToString();
                        int syncedCount = RenderRoutesList(diskJson, baseLauncher);
                        bool allSynced = syncedCount == rcfg.Routes.Count;
                        _routeSyncPfBtn.Text = allSynced ? "槽位已同步 (可重检)" : "同步槽位到 ProxiFyre (需 UAC)";
                        _routeSyncPfBtn.Variant = allSynced ? ButtonVariant.Secondary : ButtonVariant.Primary;
                        _routeSyncPfBtn.UpdatePreferredWidth();
                        UpdateRoutesHeaderLayout();

                        if (!routesValid)
                        {
                            _routeStatusLabel.ForeColor = _theme.DangerFg;
                            _routeStatusLabel.Text = "routes.json 损坏（已阻止保存覆盖，当前仅预览默认槽位）: " + (routesErr ?? "结构无效");
                            _routeSaveAliasBtn.Enabled = false;
                            _routeSyncPfBtn.Enabled = false;
                        }
                        else if (ok)
                        {
                            int nodeCnt = 0;
                            foreach (RouteEntry re in rcfg.Routes)
                            {
                                MihomoProxyInfo g;
                                if (!string.IsNullOrEmpty(re.Group) && snap.TryGetValue(re.Group, out g))
                                {
                                    nodeCnt = g.All.Count;
                                    break;
                                }
                            }
                            _routeStatusLabel.ForeColor = _theme.SuccessFg;
                            string defNote = string.IsNullOrEmpty(rcfg.DefaultRoute) ? "" : (" · 默认 shell: " + rcfg.DefaultRoute);
                            _routeStatusLabel.Text = string.Format("已连接 {0} · 可选节点 {1} 项 · PF 已同步 {2}/{3}{4}",
                                ctrl.Source, nodeCnt, syncedCount, rcfg.Routes.Count, defNote);
                            if (showToast) _footerStatus.Text = "多路路由状态已刷新";
                        }
                        else
                        {
                            _routeStatusLabel.ForeColor = _theme.WarningFg;
                            _routeStatusLabel.Text = "Mihomo 未连接 (" + (err ?? "不可达") + ") · 外部混合端口槽位仍可使用";
                        }
                        PopulateSelectedRouteEditor();
                    }));
                }
                catch { _routesBusy = false; }
            });
        }

        private void SetRoutesButtonsEnabled(bool enabled)
        {
            _routeRefreshBtn.Enabled = enabled;
            _routeSubRefreshBtn.Enabled = enabled;
            _routePingAllBtn.Enabled = enabled;
            _routeSyncPfBtn.Enabled = enabled && !_elevatedBusy && !_routesConfigCorrupt;
            _routeSwitchBtn.Enabled = enabled;
            _routeSaveAliasBtn.Enabled = enabled && !_routesConfigCorrupt;
        }

        private int MeasureRouteColumnWidth(string header, IEnumerable<string> samples, bool firstColumn = false)
        {
            int subPadding = GdiHelper.Scale(_routeListView, firstColumn ? 20 : 16);
            int headerPadding = GdiHelper.Scale(_routeListView, 16);
            int width = TextRenderer.MeasureText(header ?? "", _fonts.SmallBold, new Size(int.MaxValue, int.MaxValue),
                TextFormatFlags.SingleLine).Width + headerPadding;
            foreach (string sample in samples ?? Enumerable.Empty<string>())
                width = Math.Max(width, TextRenderer.MeasureText(sample ?? "", _routeListView.Font,
                    new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width + subPadding);
            return width + GdiHelper.Scale(_routeListView, 2);
        }

        private void UpdateRoutesHeaderLayout()
        {
            if (_routesHeaderLayout == null || _updatingRoutesHeader) return;
            _updatingRoutesHeader = true;
            try
            {
                RowStyle warningRow = _routesHeaderLayout.RowStyles[3];
                warningRow.SizeType = SizeType.Absolute;
                warningRow.Height = _showTrayWarning ? _fonts.Small.Height + 2 : 0F;
                _routesHeaderLayout.PerformLayout();
                int headerHeight = _routesHeaderLayout.Height + _routesHeaderCard.Padding.Vertical;
                if (_routesHeaderCard.Height != headerHeight) _routesHeaderCard.Height = headerHeight;
            }
            finally { _updatingRoutesHeader = false; }
        }

        private void UpdateRouteColumnWidths()
        {
            if (_routeListView == null || _routeListView.Columns.Count < 9) return;
            int[] fixedWidths = {
                MeasureRouteColumnWidth("别名", new[] { "v2rayn" }, true),
                MeasureRouteColumnWidth("端口", new[] { "17001" }),
                MeasureRouteColumnWidth("分组", new[] { "新加坡出口", "混合端口" }),
                0,
                MeasureRouteColumnWidth("延迟", new[] { "1234ms" }),
                MeasureRouteColumnWidth("地区", new[] { "UK" }),
                MeasureRouteColumnWidth("PF", new[] { "OK", "未同步" }),
                MeasureRouteColumnWidth("出口", new[] { "GB", "—" }),
                MeasureRouteColumnWidth("自检", new[] { "PASS", "WARN", "FAIL", "SKIP", "复查中" })
            };
            int fixedTotal = fixedWidths.Where((width, index) => index != 3).Sum();
            int minimumNode = GdiHelper.Scale(_routeListView, 110);
            int clientWidth = Math.Max(0, _routeListView.ClientSize.Width - SystemInformation.VerticalScrollBarWidth);
            fixedWidths[3] = Math.Max(minimumNode, clientWidth - fixedTotal);
            for (int i = 0; i < fixedWidths.Length; i++) _routeListView.Columns[i].Width = fixedWidths[i];
        }

        private int RenderRoutesList(string cfgJson, string baseLauncher)
        {
            int prevSelectedPort = -1;
            if (_routeListView.SelectedItems.Count > 0)
            {
                RouteEntry prev = _routeListView.SelectedItems[0].Tag as RouteEntry;
                if (prev != null) prevSelectedPort = prev.Port;
            }

            _routeListView.BeginUpdate();
            _routeListView.Items.Clear();
            int syncedCount = 0;
            List<RouteVerifyRow> verifyRows = RouteVerifyMapper.Map(_routesConfig == null ? null : _routesConfig.Routes,
                _verifyReport == null ? null : _verifyReport.Results);
            ListViewItem toSelect = null;
            if (_routesConfig != null)
            {
                foreach (RouteEntry r in _routesConfig.Routes)
                {
                    string ep, slotExe;
                    bool synced = !string.IsNullOrEmpty(cfgJson)
                        && ConfigHelper.TryFindDedicatedRouteSlot(cfgJson, r.Port, baseLauncher, out ep, out slotExe)
                        && File.Exists(slotExe);
                    if (synced) syncedCount++;

                    string nowNode = "-";
                    string delayTxt = "-";
                    if (string.Equals(r.Mode, "direct", StringComparison.OrdinalIgnoreCase))
                    {
                        nowNode = "混合端口 127.0.0.1:" + r.Port;
                    }
                    else if (!string.IsNullOrEmpty(r.Group) && _mihomoSnapshot != null)
                    {
                        MihomoProxyInfo grp;
                        if (_mihomoSnapshot.TryGetValue(r.Group, out grp))
                        {
                            nowNode = string.IsNullOrEmpty(grp.Now) ? "-" : grp.Now;
                            MihomoProxyInfo nd;
                            if (!string.IsNullOrEmpty(grp.Now) && _mihomoSnapshot.TryGetValue(grp.Now, out nd) && nd.LastDelay > 0)
                                delayTxt = nd.LastDelay + "ms";
                        }
                    }

                    ListViewItem item = new ListViewItem(r.Name);
                    item.Tag = r;
                    item.SubItems.Add(r.Port.ToString());
                    item.SubItems.Add(string.Equals(r.Mode, "direct", StringComparison.OrdinalIgnoreCase) ? "混合端口" : (r.Group ?? "Mihomo"));
                    item.SubItems.Add(nowNode);
                    item.SubItems.Add(delayTxt);
                    item.SubItems.Add(string.IsNullOrEmpty(r.Region) ? "-" : r.Region);
                    item.SubItems.Add(synced ? "OK" : "未同步");
                    RouteVerifyRow vr = verifyRows.FirstOrDefault(x => x.Route != null && x.Route.Port == r.Port);
                    item.SubItems.Add(vr == null ? "—" : vr.Country);
                    item.SubItems.Add(vr == null ? "—" : vr.Status);
                    ApplyRouteVerifyToItem(item, vr);
                    _routeListView.Items.Add(item);
                    if (prevSelectedPort > 0 && r.Port == prevSelectedPort)
                        toSelect = item;
                }
            }
            if (toSelect == null && _routeListView.Items.Count > 0) toSelect = _routeListView.Items[0];
            if (toSelect != null) toSelect.Selected = true;
            _routeListView.EndUpdate();
            return syncedCount;
        }

        private RouteEntry GetSelectedRouteEntry()
        {
            if (_routeListView.SelectedItems.Count == 0) return null;
            return _routeListView.SelectedItems[0].Tag as RouteEntry;
        }

        private void PopulateSelectedRouteEditor()
        {
            RouteEntry r = GetSelectedRouteEntry();
            if (r == null)
            {
                _routeAliasBox.Text = "";
                _routeRegionCombo.SelectedIndex = 0;
                _routeNodeCombo.Items.Clear();
                _routeNodeCombo.Enabled = false;
                _routeSwitchBtn.Enabled = false;
                return;
            }
            _routeAliasBox.Text = r.Name;
            int regIdx = 0;
            if (!string.IsNullOrEmpty(r.Region))
            {
                for (int i = 0; i < Program.SupportedRegions.Length; i++)
                {
                    if (string.Equals(r.Region, Program.SupportedRegions[i], StringComparison.OrdinalIgnoreCase))
                    {
                        regIdx = i + 1;
                        break;
                    }
                }
            }
            _routeRegionCombo.SelectedIndex = regIdx;

            bool isMihomo = !string.Equals(r.Mode, "direct", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrEmpty(r.Group);
            _selectedRouteCandidates.Clear();
            MihomoProxyInfo grp = null;
            if (isMihomo && _mihomoSnapshot != null && _mihomoSnapshot.TryGetValue(r.Group, out grp))
            {
                _selectedRouteCandidates.AddRange(grp.All);
            }
            _routeFilterBox.Enabled = isMihomo && _selectedRouteCandidates.Count > 0;
            _routeNodeCombo.Enabled = isMihomo && _selectedRouteCandidates.Count > 0;
            _routeSwitchBtn.Enabled = !_routesBusy && isMihomo && _selectedRouteCandidates.Count > 0;
            RebuildNodeComboItems(grp != null ? grp.Now : null);
        }

        private void RebuildNodeComboItems()
        {
            RouteEntry r = GetSelectedRouteEntry();
            string cur = null;
            MihomoProxyInfo grp;
            if (r != null && !string.IsNullOrEmpty(r.Group) && _mihomoSnapshot != null && _mihomoSnapshot.TryGetValue(r.Group, out grp))
                cur = grp.Now;
            RebuildNodeComboItems(cur);
        }

        private void RebuildNodeComboItems(string currentNode)
        {
            string kw = (_routeFilterBox.Text ?? "").Trim();
            _routeNodeCombo.BeginUpdate();
            _routeNodeCombo.Items.Clear();
            int selIdx = -1;
            for (int i = 0; i < _selectedRouteCandidates.Count; i++)
            {
                string cand = _selectedRouteCandidates[i];
                if (kw.Length > 0 && cand.IndexOf(kw, StringComparison.OrdinalIgnoreCase) < 0) continue;
                int idx = _routeNodeCombo.Items.Add(cand);
                if (!string.IsNullOrEmpty(currentNode) && string.Equals(cand, currentNode, StringComparison.OrdinalIgnoreCase))
                    selIdx = idx;
            }
            if (selIdx >= 0) _routeNodeCombo.SelectedIndex = selIdx;
            else if (_routeNodeCombo.Items.Count > 0) _routeNodeCombo.SelectedIndex = 0;
            _routeNodeCombo.EndUpdate();
        }

        private void OnSwitchRouteNodeClick(object sender, EventArgs e)
        {
            RouteEntry r = GetSelectedRouteEntry();
            if (r == null || string.IsNullOrEmpty(r.Group)) return;
            string node = _routeNodeCombo.SelectedItem as string;
            if (string.IsNullOrEmpty(node)) return;
            if (_routesBusy) return;

            _routesBusy = true;
            SetRoutesButtonsEnabled(false);
            string groupName = r.Group;
            string routeName = r.Name;
            int port = r.Port;
            RoutesConfig rcfg = _routesConfig ?? MihomoApiClient.LoadRoutesConfig();

            ThreadPool.QueueUserWorkItem(delegate
            {
                string err = null;
                bool ok = false;
                try
                {
                    MihomoControllerInfo ctrl = MihomoApiClient.ResolveController(rcfg);
                    ok = MihomoApiClient.SwitchGroupNode(ctrl, groupName, node, out err);
                }
                catch (Exception ex) { err = ex.Message; }
                if (IsDisposed || !IsHandleCreated) { _routesBusy = false; return; }
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) { _routesBusy = false; return; }
                        _routesBusy = false;
                        SetRoutesButtonsEnabled(true);
                        if (ok)
                        {
                            _footerStatus.Text = string.Format("已切换 {0} (:{1}) -> {2}；Clash Verge 重启后恢复其记录的节点", routeName, port, node);
                            RefreshRoutesAsync(false);
                            RequestRouteRecheck(routeName, port);
                        }
                        else
                        {
                            PopulateSelectedRouteEditor();
                            MessageBox.Show(this, "热切换节点失败:\n" + err, "切换失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        }
                    }));
                }
                catch { _routesBusy = false; }
            });
        }

        private void RequestRouteRecheck(string routeName, int port)
        {
            if (string.IsNullOrEmpty(routeName) || port <= 0) return;
            if (!MihomoApiClient.IsValidRouteName(routeName))
            {
                MarkRouteRecheckFailure(routeName, port, "无效的路由别名，未执行复查");
                return;
            }
            MarkRouteRecheckPending(routeName, port);
            bool launch = false;
            lock (_recheckGate)
            {
                if (!_pendingRouteRechecks.Any(r => r.Port == port && string.Equals(r.Name, routeName, StringComparison.OrdinalIgnoreCase)))
                    _pendingRouteRechecks.Add(new RouteRecheckRequest { Name = routeName, Port = port });
                if (Interlocked.CompareExchange(ref _verifyRunning, 1, 0) == 0)
                {
                    _pendingRouteRechecks.RemoveAll(r => r.Port == port && string.Equals(r.Name, routeName, StringComparison.OrdinalIgnoreCase));
                    launch = true;
                }
            }
            if (launch) LaunchRouteRecheck(new RouteRecheckRequest { Name = routeName, Port = port });
        }

        private void MarkRouteRecheckPending(string routeName, int port)
        {
            _routeRechecks[port] = new RouteRecheckState {
                Name = routeName, Status = "复查中", Tooltip = "节点已切换，正在复查"
            };
            if (_verifyReport == null) _verifyReport = new VerifyReport();
            RouteVerifyMapper.RemoveTarget(_verifyReport.Results, routeName, port);
            _verifyReport.Error = null;
            ApplyVerifyReportToUi(_verifyReport, "节点已切换，正在复查…", false);
        }

        private void MarkRouteRecheckFailure(string routeName, int port, string error)
        {
            _routeRechecks[port] = new RouteRecheckState {
                Name = routeName, Status = "—", Tooltip = "节点已切换，复查失败：" + error
            };
            if (_verifyReport == null) _verifyReport = new VerifyReport();
            _verifyReport.Error = error;
            ApplyVerifyReportToUi(_verifyReport, "复查失败：" + error, true);
        }

        private void StartNextPendingRecheck()
        {
            RouteRecheckRequest request = null;
            lock (_recheckGate)
            {
                if (_pendingRouteRechecks.Count == 0 || Interlocked.CompareExchange(ref _verifyRunning, 1, 0) != 0) return;
                request = _pendingRouteRechecks[0];
                _pendingRouteRechecks.RemoveAt(0);
            }
            LaunchRouteRecheck(request);
        }

        private void LaunchRouteRecheck(RouteRecheckRequest request)
        {
            ThreadPool.QueueUserWorkItem(delegate
            {
                VerifyReport one = null;
                string error = null;
                try
                {
                    if (!MihomoApiClient.IsValidRouteName(request.Name)) throw new InvalidOperationException("无效的路由别名");
                    one = VerifyReport.Run(Program.FindPwsh(), Program.GetControlScriptPath(), request.Name);
                    error = one.Error;
                }
                catch (Exception ex) { error = ex.Message; }
                finally { Interlocked.Exchange(ref _verifyRunning, 0); }
                if (IsDisposed || !IsHandleCreated) return;
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        VerifyReport report = _verifyReport ?? new VerifyReport();
                        VerifyReport.TargetResult fresh = one == null ? null : one.Results.FirstOrDefault(r => r != null &&
                            (string.Equals(r.Name, request.Name, StringComparison.OrdinalIgnoreCase) || r.Port == request.Port));
                        if (!string.IsNullOrEmpty(error) || fresh == null)
                        {
                            MarkRouteRecheckFailure(request.Name, request.Port, error ?? "复查结果缺少槽位");
                        }
                        else
                        {
                            RouteVerifyMapper.UpsertTarget(report.Results, fresh);
                            report.Error = null;
                            report.InSession = one.InSession;
                            _routeRechecks.Remove(request.Port);
                            ApplyVerifyReportToUi(report, null, false);
                        }
                        StartNextPendingRecheck();
                    }));
                }
                catch (InvalidOperationException) { }
            });
        }

        private void OnPingAllRoutesClick(object sender, EventArgs e)
        {
            if (_routesBusy) return;
            RoutesConfig rcfg = _routesConfig ?? MihomoApiClient.LoadRoutesConfig();
            string grpName = "美国出口";
            foreach (RouteEntry re in rcfg.Routes)
            {
                if (!string.Equals(re.Mode, "direct", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrEmpty(re.Group))
                {
                    grpName = re.Group;
                    break;
                }
            }
            _routesBusy = true;
            SetRoutesButtonsEnabled(false);
            _routeStatusLabel.Text = "正在并发测速全部节点...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                Dictionary<string, int> delays = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
                string err = null;
                bool ok = false;
                try
                {
                    MihomoControllerInfo ctrl = MihomoApiClient.ResolveController(rcfg);
                    ok = MihomoApiClient.MeasureGroupDelays(ctrl, grpName, out delays, out err);
                }
                catch (Exception ex) { err = ex.Message; }
                if (IsDisposed || !IsHandleCreated) { _routesBusy = false; return; }
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) { _routesBusy = false; return; }
                        _routesBusy = false;
                        SetRoutesButtonsEnabled(true);
                        if (ok)
                        {
                            _footerStatus.Text = string.Format("测速完成：{0} 个节点在线响应", delays.Count);
                            RefreshRoutesAsync(false);
                        }
                        else
                        {
                            _routeStatusLabel.ForeColor = _theme.WarningFg;
                            _routeStatusLabel.Text = "测速失败: " + (err ?? "未知错误");
                            PopulateSelectedRouteEditor();
                        }
                    }));
                }
                catch { _routesBusy = false; }
            });
        }

        private void OnRefreshProvidersClick(object sender, EventArgs e)
        {
            if (_routesBusy) return;
            RoutesConfig rcfg = _routesConfig ?? MihomoApiClient.LoadRoutesConfig();
            _routesBusy = true;
            SetRoutesButtonsEnabled(false);
            _routeStatusLabel.Text = "正在触发 Mihomo 刷新远程订阅...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                int count = 0;
                string err = null;
                bool ok = false;
                try
                {
                    MihomoControllerInfo ctrl = MihomoApiClient.ResolveController(rcfg);
                    ok = MihomoApiClient.RefreshHttpProviders(ctrl, out count, out err);
                }
                catch (Exception ex) { err = ex.Message; }
                if (IsDisposed || !IsHandleCreated) { _routesBusy = false; return; }
                try
                {
                    BeginInvoke(new MethodInvoker(delegate
                    {
                        if (IsDisposed) { _routesBusy = false; return; }
                        _routesBusy = false;
                        SetRoutesButtonsEnabled(true);
                        if (ok)
                        {
                            _footerStatus.Text = string.Format("已刷新 {0} 个远程订阅提供者", count);
                            RefreshRoutesAsync(false);
                        }
                        else
                        {
                            PopulateSelectedRouteEditor();
                            MessageBox.Show(this, "刷新订阅失败:\n" + err, "刷新失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        }
                    }));
                }
                catch { _routesBusy = false; }
            });
        }

        private void OnSaveRouteAliasClick(object sender, EventArgs e)
        {
            RouteEntry r = GetSelectedRouteEntry();
            if (r == null) return;
            string newAlias = (_routeAliasBox.Text ?? "").Trim();
            if (!MihomoApiClient.IsValidRouteName(newAlias))
            {
                MessageBox.Show(this, "路由别名仅允许字母/数字开头，包含字母、数字、.、_、-，最多 32 字符。", "别名无效", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            // 保存前实时重读磁盘最新 routes.json，保留命令行刚改过的 defaultRoute 与其他槽位，绝不拿旧窗口快照覆盖。
            string routesPath = MihomoApiClient.GetRoutesFilePath();
            RoutesConfig freshCfg;
            string loadErr;
            if (!MihomoApiClient.TryLoadRoutesConfig(routesPath, out freshCfg, out loadErr))
            {
                MessageBox.Show(this, "磁盘 routes.json 格式或结构损坏，已阻止覆盖保存:\n" + loadErr, "读取失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            RouteEntry target = null;
            foreach (RouteEntry item in freshCfg.Routes)
            {
                if (item.Port == r.Port)
                {
                    target = item;
                    break;
                }
            }
            if (target == null)
            {
                MessageBox.Show(this, "磁盘 routes.json 中已不存在端口 " + r.Port + "，请先点击“刷新状态”。", "槽位已变更", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            foreach (RouteEntry other in freshCfg.Routes)
            {
                if (other != target && string.Equals(other.Name, newAlias, StringComparison.OrdinalIgnoreCase))
                {
                    MessageBox.Show(this, "别名 '" + newAlias + "' 已被端口 " + other.Port + " 使用。", "别名冲突", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
            }
            int selIdx = _routeRegionCombo.SelectedIndex;
            string selReg = (selIdx >= 1 && selIdx <= Program.SupportedRegions.Length) ? Program.SupportedRegions[selIdx - 1] : "";
            string prevAlias = target.Name;
            target.Name = newAlias;
            target.Region = selReg;
            if (!string.IsNullOrEmpty(freshCfg.DefaultRoute) &&
                string.Equals(freshCfg.DefaultRoute, prevAlias, StringComparison.OrdinalIgnoreCase))
            {
                freshCfg.DefaultRoute = newAlias;
            }
            try
            {
                MihomoApiClient.SaveRoutesConfig(freshCfg, routesPath);
                _routesConfig = freshCfg;
                _routesConfigCorrupt = false;
                string diskJson = File.Exists(Program.ConfigPath) ? File.ReadAllText(Program.ConfigPath, Encoding.UTF8) : "";
                RenderRoutesList(diskJson, Program.GetLauncherPath());
                PopulateSelectedRouteEditor();
                _footerStatus.Text = string.Format("已更新端口 {0} 别名为 '{1}'（免 UAC，立即生效）", target.Port, newAlias);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "保存 routes.json 失败:\n" + ex.Message, "保存失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void OnSyncRoutesToProxiFyreClick(object sender, EventArgs e)
        {
            if (_routesBusy || _elevatedBusy || (_ctx != null && _ctx.IsElevatedOpBusy())) return;
            if (HasUnsavedChanges(_jsonEditor.Text, _savedText, EndpointEdited))
            {
                MessageBox.Show(this,
                    "当前配置窗口中存在尚未保存的修改。\n\n为避免覆盖或意外提交草稿，请先点击底部“保存并刷新重加载”（或“重新读取”放弃草稿）后再同步路由槽位。",
                    "存在未保存修改", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            if (!File.Exists(Program.ConfigPath))
            {
                MessageBox.Show(this, "未找到磁盘配置文件: " + Program.ConfigPath, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            string diskJson;
            string diskHash;
            try
            {
                byte[] diskBytes = File.ReadAllBytes(Program.ConfigPath);
                diskHash = ConfigHelper.ComputeSha256Hex(diskBytes);
                diskJson = Encoding.UTF8.GetString(diskBytes);
                if (diskJson.Length > 0 && diskJson[0] == '\uFEFF') diskJson = diskJson.Substring(1);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "读取磁盘配置失败:\n" + ex.Message, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            RoutesConfig rcfg;
            string routesErr;
            if (!MihomoApiClient.TryLoadRoutesConfig(MihomoApiClient.GetRoutesFilePath(), out rcfg, out routesErr))
            {
                MessageBox.Show(this, "routes.json 格式损坏，已阻止同步:\n" + routesErr, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            string baseLauncher = Program.GetLauncherPath();
            string copyErr;
            if (!ConfigHelper.SyncRouteLaunchers(rcfg, baseLauncher, out copyErr))
            {
                MessageBox.Show(this, "复制路由槽位启动壳失败:\n" + copyErr, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            if (!File.Exists(MihomoApiClient.GetRoutesFilePath()))
            {
                try { MihomoApiClient.SaveRoutesConfig(rcfg); } catch { }
            }

            string merged;
            bool changed;
            string mergeErr;
            if (!ConfigHelper.TryMergeRouteSlots(diskJson, rcfg, baseLauncher, out merged, out changed, out mergeErr))
            {
                MessageBox.Show(this, "合并路由槽位到配置失败:\n" + mergeErr, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            if (!changed)
            {
                _footerStatus.Text = "ProxiFyre 路由槽位已是最新，无需 UAC 重载";
                RefreshRoutesAsync(false);
                return;
            }

            if (!TryBeginFormElevatedOp()) return;
            _footerStatus.Text = "正在写入路由槽位并重载 ProxiFyreService ...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                string saveErr = null;
                bool ok = false;
                try
                {
                    ok = ConfigHelper.SaveAndSyncRoutesElevated(merged, diskHash, NotifyStillRunning, out saveErr);
                }
                catch (Exception ex)
                {
                    saveErr = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    EndFormElevatedOp();
                    if (IsDisposed) return;
                    if (!ok)
                    {
                        if (!string.IsNullOrEmpty(saveErr))
                        {
                            _footerStatus.Text = "同步路由槽位失败";
                            MessageBox.Show(this, "同步路由槽位到 ProxiFyre 失败:\n" + saveErr, "同步失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        }
                        else
                        {
                            _footerStatus.Text = "已取消 UAC 授权，未做更改";
                        }
                        return;
                    }
                    if (!HasUnsavedChanges(_jsonEditor.Text, _savedText, EndpointEdited))
                    {
                        LoadConfigFromDisk();
                        _footerStatus.Text = "已同步全部路由槽位（备份位于 app-config.json.bak，后续切节点免 UAC）";
                    }
                    else
                    {
                        _footerStatus.Text = "路由槽位已同步到磁盘，但检测到窗口存在新草稿未自动覆盖；请核对或点击“重新读取”";
                    }
                    bool svcUp = Program.IsServiceRunning();
                    UpdateServiceStatusBanner(svcUp, ConfigHelper.ExtractPrimaryEndpoint(_jsonEditor.Text), svcUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                    RefreshRoutesAsync(false);
                };
                PostElevatedCompletion(finish);
            });
        }

        private void OpenSelectedRouteShell()
        {
            RouteEntry r = GetSelectedRouteEntry();
            if (r == null || _ctx == null) return;
            _ctx.OpenShell("", r.Name);
        }

        private void OnSaveAndReload(object sender, EventArgs e)
        {
            if (_elevatedBusy) return;
            // 普通页直接校验当前输入。高级页允许先在 JSON 中修复损坏的配置。
            if (_activePage == 3) RefreshAfterJsonEdit();
            if ((_activePage != 3 || EndpointEdited) && !SyncEndpointBoxesIntoEditor(true))
                return;

            string validEp;
            string valErr;
            if (!ConfigHelper.ValidateAppConfigJson(_jsonEditor.Text, out validEp, out valErr))
            {
                MessageBox.Show(this, "配置校验失败，已阻止保存:\n" + valErr, "校验失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            // 磁盘并发修改预检：防止在打开本窗口期间，终端执行 route sync-pf 或 ProxiFyreUI 改动了 app-config.json 而被旧快照静默覆盖。
            string currentDiskHash;
            try
            {
                currentDiskHash = ConfigHelper.ComputeFileSha256Hex(Program.ConfigPath);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "读取磁盘配置哈希失败，已阻止保存:\n" + ex.Message, "读取失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            if (!string.Equals(currentDiskHash, _loadedDiskHash, StringComparison.OrdinalIgnoreCase))
            {
                MessageBox.Show(this,
                    "检测到磁盘上的 app-config.json 在打开本窗口后已被其他程序修改（例如 xq_wintun route sync-pf 或 ProxiFyreUI）。\n\n为防止丢失路由槽位或外部规则，已阻止保存。请先点击左下角“重新读取”载入最新配置后再修改保存。",
                    "磁盘配置已变更",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning);
                _footerStatus.Text = "磁盘配置已变更，已阻止覆盖（请先重新读取）";
                return;
            }

            if (!TryBeginFormElevatedOp()) return;
            string jsonToSave = _jsonEditor.Text;
            string expectedOrigHash = _loadedDiskHash;
            _footerStatus.Text = "正在写入配置并重启 ProxiFyreService ...";
            ThreadPool.QueueUserWorkItem(delegate
            {
                string applyErr = null;
                bool applied = false;
                try
                {
                    applied = ConfigHelper.SaveAndReloadElevated(jsonToSave, expectedOrigHash, NotifyStillRunning, out applyErr);
                }
                catch (Exception ex)
                {
                    applyErr = ex.Message;
                }
                MethodInvoker finish = delegate
                {
                    EndFormElevatedOp();
                    if (IsDisposed) return;
                    if (applied)
                    {
                        _savedText = jsonToSave;
                        // 回调到达前磁盘可能已再次变化，只认本次实际提交的内容。
                        _loadedDiskHash = ConfigHelper.ComputeSha256Hex(Encoding.UTF8.GetBytes(jsonToSave));
                        bool nowUp = Program.IsServiceRunning();
                        UpdateServiceStatusBanner(nowUp, validEp, nowUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                        _footerStatus.Text = "已保存并成功重载 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
                        UpdateDirtyIndicator();
                        MessageBox.Show(
                            this,
                            "app-config.json 已保存（旧配置已备份至 app-config.json.bak），ProxiFyreService 重载成功！",
                            "应用成功",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Information);
                    }
                    else if (!string.IsNullOrEmpty(applyErr))
                    {
                        UpdateServiceStatusBanner(Program.IsServiceRunning(), "未确认");
                        _footerStatus.Text = "保存或重载失败";
                        MessageBox.Show(this, "保存或重载失败:\n" + applyErr, "应用失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    else
                    {
                        _footerStatus.Text = "已取消 UAC 授权，未做更改";
                    }
                };
                PostElevatedCompletion(finish);
            });
        }
    }

    // 列表按行显示程序时用的文件图标缓存（高质量位图缓存），取不到图标的条目用通用图标
    internal sealed class EntryIconCache : IDisposable
    {
        private readonly Dictionary<string, Bitmap> _cache = new Dictionary<string, Bitmap>(StringComparer.OrdinalIgnoreCase);
        private readonly Bitmap _fallback;

        public EntryIconCache()
        {
            _fallback = IconToBitmap(SystemIcons.Application, 24);
        }

        public Bitmap GetIcon(string path)
        {
            if (string.IsNullOrEmpty(path)) return _fallback;
            Bitmap bmp;
            if (_cache.TryGetValue(path, out bmp)) return bmp;
            bmp = _fallback;
            try
            {
                if (File.Exists(path))
                {
                    using (Icon icon = Icon.ExtractAssociatedIcon(path))
                    {
                        if (icon != null) bmp = IconToBitmap(icon, 24);
                    }
                }
            }
            catch { }
            _cache[path] = bmp;
            return bmp;
        }

        private static Bitmap IconToBitmap(Icon icon, int size)
        {
            Bitmap bmp = new Bitmap(size, size);
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.Clear(Color.Transparent);
                g.DrawIcon(icon, new Rectangle(0, 0, size, size));
            }
            return bmp;
        }

        public void Dispose()
        {
            HashSet<Bitmap> disposed = new HashSet<Bitmap>();
            foreach (Bitmap bmp in _cache.Values)
            {
                if (bmp != null && bmp != _fallback && disposed.Add(bmp)) bmp.Dispose();
            }
            _cache.Clear();
            if (_fallback != null) _fallback.Dispose();
        }
    }

    // 现代规则列表页（代理程序或排除列表）：顶部工具栏 + 内联快速输入框 + 自绘圆角列表（支持拖放与右键菜单）
    internal sealed class EntryListPanel : TableLayoutPanel
    {
        private readonly bool _forExcludes;
        private readonly EntryIconCache _icons;
        private readonly UiFonts _fonts;
        private UiTheme _theme;
        private readonly Panel _errorBanner;
        private readonly Label _errorLabel;
        private readonly FluentButton _fixJsonBtn;
        private readonly FluentButton _addFilesBtn;
        private readonly FluentButton _addRunningBtn;
        private readonly FluentButton _addFolderBtn;
        private readonly FluentButton _removeBtn;
        private readonly FluentTextBox _manualBox;
        private readonly FluentButton _manualAddBtn;
        private readonly Panel _listFrame;
        private readonly ModernListView _list;
        private readonly ContextMenuStrip _contextMenu;
        private readonly ToolStripMenuItem _ctxCopyItem;
        private readonly ToolStripMenuItem _ctxLocateItem;
        private readonly ToolStripMenuItem _ctxRemoveItem;
        private readonly List<Control> _editControls = new List<Control>();
        private string _lockedEntry;
        private bool _fittingColumns;
        private bool _dragHover;

        public event Action<IList<string>> AddRequested;
        public event Action<IList<string>> RemoveRequested;
        public event Action FixJsonRequested;

        public EntryListPanel(bool forExcludes, EntryIconCache icons, UiTheme theme, UiFonts fonts)
        {
            _forExcludes = forExcludes;
            _icons = icons;
            _fonts = fonts;
            _theme = theme;

            Dock = DockStyle.Fill;
            AllowDrop = true;
            ColumnCount = 1;
            RowCount = 4;
            ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.Percent, 100F));

            // 0. 异常告警条（仅解析失败时显示）
            _errorBanner = new DoubleBufferedPanel();
            _errorBanner.Dock = DockStyle.Top;
            _errorBanner.Height = 44;
            _errorBanner.Padding = new Padding(12, 6, 10, 6);
            _errorBanner.Margin = new Padding(0, 0, 0, 10);
            _errorBanner.Visible = false;
            _errorBanner.Paint += OnPaintErrorBanner;

            _fixJsonBtn = new FluentButton("前往高级 JSON 修复", ButtonVariant.Danger, theme, fonts);
            _fixJsonBtn.Dock = DockStyle.Right;
            _fixJsonBtn.Height = 30;
            _fixJsonBtn.Click += delegate { if (FixJsonRequested != null) FixJsonRequested(); };

            _errorLabel = new Label();
            _errorLabel.Dock = DockStyle.Fill;
            _errorLabel.Font = fonts.Body;
            _errorLabel.TextAlign = ContentAlignment.MiddleLeft;
            _errorLabel.AutoEllipsis = true;
            _errorBanner.Controls.Add(_errorLabel);
            _errorBanner.Controls.Add(_fixJsonBtn);
            Controls.Add(_errorBanner, 0, 0);

            // 1. 顶部操作工具栏（固定单行高度，避免 FlowLayoutPanel 产生多余空白）
            Panel toolBar = new Panel();
            toolBar.Dock = DockStyle.Top;
            toolBar.Height = 36;
            toolBar.Margin = new Padding(0, 0, 0, 10);

            _addFilesBtn = MakeToolButton("+ 程序文件", ButtonVariant.Secondary, OnAddFiles);
            _addRunningBtn = MakeToolButton("+ 运行中进程", ButtonVariant.Secondary, OnAddRunning);
            _addFolderBtn = MakeToolButton("+ 文件夹", ButtonVariant.Secondary, OnAddFolder);
            _removeBtn = MakeToolButton("移除所选", ButtonVariant.Danger, OnRemoveSelected);

            int bx = 0;
            foreach (FluentButton b in new[] { _addFilesBtn, _addRunningBtn, _addFolderBtn })
            {
                b.Location = new Point(bx, 1);
                toolBar.Controls.Add(b);
                bx += b.Width + 8;
            }
            _removeBtn.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _removeBtn.Location = new Point(toolBar.Width - _removeBtn.Width, 1);
            toolBar.Controls.Add(_removeBtn);
            Controls.Add(toolBar, 0, 1);

            // 2. 内联手动添加栏
            TableLayoutPanel manualRow = new TableLayoutPanel();
            manualRow.Dock = DockStyle.Top;
            manualRow.AutoSize = true;
            manualRow.ColumnCount = 2;
            manualRow.RowCount = 1;
            manualRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            manualRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            manualRow.Margin = new Padding(0, 0, 0, 12);

            _manualBox = new FluentTextBox(theme, "输入进程名、路径或通配模式（如 Code.exe），回车添加；也可直接拖入程序或文件夹", fonts);
            _manualBox.Dock = DockStyle.Fill;
            _manualBox.Margin = new Padding(0, 0, 8, 0);
            _manualBox.Inner.KeyDown += delegate (object s, KeyEventArgs e)
            {
                if (e.KeyCode != Keys.Enter) return;
                e.SuppressKeyPress = true;
                OnAddManual(s, e);
            };
            manualRow.Controls.Add(_manualBox, 0, 0);
            _editControls.Add(_manualBox);

            _manualAddBtn = new FluentButton("添加", ButtonVariant.Secondary, theme, fonts);
            _manualAddBtn.Click += OnAddManual;
            manualRow.Controls.Add(_manualAddBtn, 1, 0);
            _editControls.Add(_manualAddBtn);
            Controls.Add(manualRow, 0, 2);

            // 3. 圆角细框自绘列表（支持拖放文件/文件夹与右键菜单）
            _listFrame = new DoubleBufferedPanel();
            _listFrame.Dock = DockStyle.Fill;
            _listFrame.AllowDrop = true;
            _listFrame.Padding = new Padding(2);
            _listFrame.Paint += OnPaintListFrame;

            _contextMenu = new ContextMenuStrip();
            _contextMenu.ShowImageMargin = false;
            _contextMenu.Font = fonts.Body;
            _ctxCopyItem = new ToolStripMenuItem("复制路径", null, OnContextCopy);
            _ctxLocateItem = new ToolStripMenuItem("在资源管理器中定位", null, OnContextLocate);
            _ctxRemoveItem = new ToolStripMenuItem("移除所选", null, OnRemoveSelected);
            _contextMenu.Items.Add(_ctxCopyItem);
            _contextMenu.Items.Add(_ctxLocateItem);
            _contextMenu.Items.Add(new ToolStripSeparator());
            _contextMenu.Items.Add(_ctxRemoveItem);
            _contextMenu.Opening += OnContextMenuOpening;

            _list = new ModernListView(theme, fonts);
            _list.Dock = DockStyle.Fill;
            _list.AllowDrop = true;
            _list.ContextMenuStrip = _contextMenu;
            _list.PillColumnIndex = 1;
            _list.IconProvider = delegate (ListViewItem item) { return _icons.GetIcon((string)item.Tag); };
            _list.Columns.Add("程序 / 路径");
            _list.Columns.Add("匹配类型");
            _list.SelectedIndexChanged += delegate { UpdateRemoveEnabled(); };
            _list.ClientSizeChanged += delegate { FitColumns(); };
            _list.KeyDown += delegate (object s, KeyEventArgs e) { if (e.KeyCode == Keys.Delete) OnRemoveSelected(s, e); };

            BindDropTarget(this);
            BindDropTarget(_listFrame);
            BindDropTarget(_list);

            _listFrame.Controls.Add(_list);
            Controls.Add(_listFrame, 0, 3);

            ApplyTheme(theme);
            SetEntries(new List<string>(), null);
        }

        private void BindDropTarget(Control target)
        {
            target.DragEnter += OnListDragEnter;
            target.DragLeave += OnListDragLeave;
            target.DragDrop += OnListDragDrop;
        }

        private void SetDragHover(bool hover)
        {
            if (_dragHover == hover) return;
            _dragHover = hover;
            _listFrame.Invalidate();
        }

        private void OnListDragEnter(object sender, DragEventArgs e)
        {
            if (_list.Enabled && e.Data != null && e.Data.GetDataPresent(DataFormats.FileDrop))
            {
                e.Effect = DragDropEffects.Copy;
                SetDragHover(true);
            }
            else
            {
                e.Effect = DragDropEffects.None;
            }
        }

        private void OnListDragLeave(object sender, EventArgs e)
        {
            SetDragHover(false);
        }

        private void OnListDragDrop(object sender, DragEventArgs e)
        {
            SetDragHover(false);
            if (!_list.Enabled || e.Data == null || !e.Data.GetDataPresent(DataFormats.FileDrop)) return;
            string[] dropped = e.Data.GetData(DataFormats.FileDrop) as string[];
            List<string> entries = ConfigHelper.NormalizeDroppedPaths(dropped);
            if (entries.Count == 0) return;
            // 异步分发添加动作，确保 OLE DragDrop 立刻返回而不因后续提示弹窗冻结资源管理器。
            if (IsHandleCreated)
            {
                BeginInvoke(new MethodInvoker(delegate
                {
                    if (!IsDisposed && _list.Enabled) RequestAdd(entries);
                }));
            }
            else
            {
                RequestAdd(entries);
            }
        }

        private static bool TryResolveLocalPath(string entry, out string localPath, out bool isFile)
        {
            localPath = null;
            isFile = false;
            if (string.IsNullOrWhiteSpace(entry)) return false;
            string candidate = entry.Trim().Replace('/', '\\');
            if (candidate.EndsWith(@"\**", StringComparison.Ordinal))
                candidate = candidate.Substring(0, candidate.Length - 3);
            else if (candidate.EndsWith(@"\*", StringComparison.Ordinal))
                candidate = candidate.Substring(0, candidate.Length - 2);
            if (candidate.IndexOfAny(new[] { '*', '?' }) >= 0) return false;
            try
            {
                if (File.Exists(candidate))
                {
                    localPath = candidate;
                    isFile = true;
                    return true;
                }
                if (Directory.Exists(candidate))
                {
                    localPath = candidate;
                    isFile = false;
                    return true;
                }
            }
            catch { }
            return false;
        }

        private void OnContextMenuOpening(object sender, System.ComponentModel.CancelEventArgs e)
        {
            if (!_list.Enabled || _list.SelectedItems.Count == 0)
            {
                e.Cancel = true;
                return;
            }
            _ctxCopyItem.Enabled = true;
            string localPath;
            bool isFile;
            _ctxLocateItem.Enabled = _list.SelectedItems.Count == 1
                && TryResolveLocalPath((string)_list.SelectedItems[0].Tag, out localPath, out isFile);
            _ctxRemoveItem.Enabled = _removeBtn.Enabled;
        }

        private void OnContextCopy(object sender, EventArgs e)
        {
            if (_list.SelectedItems.Count == 0) return;
            List<string> lines = new List<string>();
            foreach (ListViewItem item in _list.SelectedItems)
            {
                string entry = (string)item.Tag;
                if (!string.IsNullOrEmpty(entry)) lines.Add(entry);
            }
            if (lines.Count == 0) return;
            try { Clipboard.SetText(string.Join("\r\n", lines.ToArray())); }
            catch { }
        }

        private void OnContextLocate(object sender, EventArgs e)
        {
            if (_list.SelectedItems.Count != 1) return;
            string localPath;
            bool isFile;
            if (!TryResolveLocalPath((string)_list.SelectedItems[0].Tag, out localPath, out isFile)) return;
            try
            {
                if (isFile) Process.Start("explorer.exe", "/select,\"" + localPath + "\"");
                else Process.Start("explorer.exe", "\"" + localPath + "\"");
            }
            catch (Exception ex)
            {
                MessageBox.Show(FindForm(), "无法在资源管理器中定位: " + ex.Message, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private FluentButton MakeToolButton(string text, ButtonVariant variant, EventHandler onClick)
        {
            FluentButton button = new FluentButton(text, variant, _theme, _fonts);
            button.Margin = new Padding(0, 0, 8, 0);
            button.Click += onClick;
            _editControls.Add(button);
            return button;
        }

        public void ApplyTheme(UiTheme theme)
        {
            _theme = theme;
            BackColor = theme.Card;
            _errorLabel.ForeColor = theme.DangerFg;
            _fixJsonBtn.ApplyTheme(theme);
            _addFilesBtn.ApplyTheme(theme);
            _addRunningBtn.ApplyTheme(theme);
            _addFolderBtn.ApplyTheme(theme);
            _removeBtn.ApplyTheme(theme);
            _manualBox.ApplyTheme(theme);
            _manualAddBtn.ApplyTheme(theme);
            _listFrame.BackColor = theme.Card;
            _list.ApplyTheme(theme);
            _contextMenu.Renderer = new FluentMenuRenderer(theme);
            _contextMenu.BackColor = theme.Card;
            _contextMenu.ForeColor = theme.TextPrimary;
            _ctxCopyItem.ForeColor = theme.TextPrimary;
            _ctxLocateItem.ForeColor = theme.TextPrimary;
            _ctxRemoveItem.ForeColor = theme.DangerFg;
            _errorBanner.Invalidate();
            _listFrame.Invalidate();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _contextMenu.Dispose();
            }
            base.Dispose(disposing);
        }

        private void OnPaintErrorBanner(object sender, PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float s = GdiHelper.GetDpiScale(_errorBanner);
            using (SolidBrush clear = new SolidBrush(_theme.Card)) g.FillRectangle(clear, _errorBanner.ClientRectangle);
            RectangleF r = new RectangleF(0.5f, 0.5f, _errorBanner.Width - 1.5f, _errorBanner.Height - 1.5f);
            using (GraphicsPath p = GdiHelper.CreateRoundRect(r, 7f * s))
            using (SolidBrush fill = new SolidBrush(_theme.DangerBg))
            using (Pen border = new Pen(_theme.DangerBorder, 1f))
            {
                g.FillPath(fill, p);
                g.DrawPath(border, p);
            }
        }

        private void OnPaintListFrame(object sender, PaintEventArgs e)
        {
            using (SolidBrush clear = new SolidBrush(_theme.Card))
                e.Graphics.FillRectangle(clear, _listFrame.ClientRectangle);
            if (_dragHover)
            {
                using (Pen p = new Pen(_theme.Accent, 2f))
                    e.Graphics.DrawRectangle(p, 1, 1, _listFrame.Width - 2, _listFrame.Height - 2);
            }
            else
            {
                using (Pen p = new Pen(_theme.Border, 1f))
                    e.Graphics.DrawRectangle(p, 0, 0, _listFrame.Width - 1, _listFrame.Height - 1);
            }
        }

        public void SetEntries(IList<string> entries, string lockedEntry)
        {
            _lockedEntry = lockedEntry;
            _errorBanner.Visible = false;
            _list.BeginUpdate();
            try
            {
                _list.Items.Clear();
                foreach (string entry in entries)
                {
                    bool locked = IsLocked(entry);
                    ListViewItem item = new ListViewItem(entry);
                    item.SubItems.Add(ConfigHelper.DescribeEntry(entry, locked));
                    item.ToolTipText = entry;
                    item.Tag = entry;
                    if (locked)
                    {
                        item.ForeColor = SystemColors.GrayText;
                        _list.Items.Insert(0, item);
                    }
                    else
                    {
                        _list.Items.Add(item);
                    }
                }
            }
            finally
            {
                _list.EndUpdate();
            }
            _list.Enabled = true;
            foreach (Control control in _editControls) control.Enabled = true;
            UpdateRemoveEnabled();
            FitColumns();
        }

        // 配置解析不了时停用编辑，把原因显示在告警条
        public void SetError(string message)
        {
            _errorLabel.Text = message;
            _errorBanner.Visible = true;
            _list.Items.Clear();
            _list.Enabled = false;
            foreach (Control control in _editControls) control.Enabled = false;
        }

        private bool IsLocked(string entry)
        {
            return _lockedEntry != null && string.Equals(entry, _lockedEntry, StringComparison.OrdinalIgnoreCase);
        }

        private void UpdateRemoveEnabled()
        {
            bool removable = false;
            foreach (ListViewItem item in _list.SelectedItems)
            {
                if (!IsLocked((string)item.Tag))
                {
                    removable = true;
                    break;
                }
            }
            _removeBtn.Enabled = removable && _list.Enabled;
        }

        private void FitColumns()
        {
            if (_fittingColumns || _list.Columns.Count < 2 || _list.ClientSize.Width <= 40) return;
            _fittingColumns = true;
            try
            {
                int typeWidth = TextRenderer.MeasureText("文件夹（路径片段）", _list.Font).Width + GdiHelper.Scale(_list, 32);
                _list.Columns[1].Width = typeWidth;
                _list.Columns[0].Width = Math.Max(GdiHelper.Scale(_list, 180), _list.ClientSize.Width - typeWidth);
            }
            finally
            {
                _fittingColumns = false;
            }
        }

        private void OnAddFiles(object sender, EventArgs e)
        {
            using (OpenFileDialog dialog = new OpenFileDialog())
            {
                dialog.Title = _forExcludes ? "选择始终直连的程序" : "选择要走代理的程序";
                dialog.Filter = "可执行程序 (*.exe)|*.exe|所有文件 (*.*)|*.*";
                dialog.Multiselect = true;
                if (dialog.ShowDialog(FindForm()) != DialogResult.OK) return;
                RequestAdd(dialog.FileNames);
            }
        }

        private void OnAddRunning(object sender, EventArgs e)
        {
            using (ProcessPickerForm dialog = new ProcessPickerForm(_forExcludes, _theme))
            {
                if (dialog.ShowDialog(FindForm()) != DialogResult.OK) return;
                RequestAdd(dialog.SelectedEntries);
            }
        }

        private void OnAddFolder(object sender, EventArgs e)
        {
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = _forExcludes ? "选择文件夹：其中（含子目录）的程序始终直连" : "选择文件夹：其中（含子目录）的程序都走代理";
                dialog.ShowNewFolderButton = false;
                if (dialog.ShowDialog(FindForm()) != DialogResult.OK) return;
                RequestAdd(new[] { dialog.SelectedPath.TrimEnd('\\') + @"\**" });
            }
        }

        private void OnAddManual(object sender, EventArgs e)
        {
            string text = _manualBox.Text.Trim();
            if (text.Length == 0) return;
            if (RequestAdd(new[] { text })) _manualBox.Text = string.Empty;
        }

        private void OnRemoveSelected(object sender, EventArgs e)
        {
            List<string> entries = new List<string>();
            foreach (ListViewItem item in _list.SelectedItems)
            {
                string entry = (string)item.Tag;
                if (!IsLocked(entry)) entries.Add(entry);
            }
            if (entries.Count > 0 && RemoveRequested != null) RemoveRequested(entries);
        }

        // 文件选择和手动输入共用此处的确认逻辑。每个条目只询问一次。
        private bool RequestAdd(IList<string> entries)
        {
            List<string> accepted = new List<string>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string entry in entries)
            {
                if (!seen.Add(entry)) continue;
                string warning = null;
                string shell = ConfigHelper.FindShellHostMatch(entry, _forExcludes);
                if (shell != null)
                {
                    warning = _forExcludes
                        ? string.Format("“{0}” 会命中 {1}。\n排除终端或系统进程会切断继承：[TUN] 窗口里经它启动的程序将全部直连。\n\n仍要排除吗？", entry, shell)
                        : string.Format("“{0}” 会命中 {1}。\n它是终端或系统进程：加入后，经它启动的所有程序都会走代理，范围远大于单个 xq_wintun 会话。\n\n仍要加入吗？", entry, shell);
                }
                else if (ConfigHelper.IsBroadFolder(entry))
                {
                    warning = _forExcludes
                        ? string.Format("“{0}” 覆盖整个盘或 Windows 系统目录，可能同时排除终端及其子进程。\n\n仍要排除吗？", entry)
                        : string.Format("“{0}” 覆盖整个盘或 Windows 系统目录，其中的程序及其子进程都会走代理。\n\n仍要加入吗？", entry);
                }
                if (warning == null || Confirm(warning)) accepted.Add(entry);
            }
            if (accepted.Count == 0) return false;
            if (AddRequested != null) AddRequested(accepted);
            return true;
        }

        private bool Confirm(string message)
        {
            return MessageBox.Show(FindForm(), message, "xq_wintun", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }
    }

    internal sealed class RunningApp
    {
        public string Name;
        public string FilePath;
        public int Count;
    }

    // “添加运行中的进程”对话框：按可执行文件归并当前进程，点选后返回要加入列表的条目
    internal sealed class ProcessPickerForm : Form
    {
        private readonly List<RunningApp> _apps;
        private readonly EntryIconCache _icons = new EntryIconCache();
        private readonly UiFonts _fonts = new UiFonts();
        private readonly UiTheme _theme;
        private readonly string _windowsDir;
        private readonly FluentTextBox _filterBox;
        private readonly CheckBox _showSystemCheck;
        private readonly CheckBox _byNameCheck;
        private readonly Panel _listFrame;
        private readonly ModernListView _list;
        private readonly FluentButton _okButton;

        public readonly List<string> SelectedEntries = new List<string>();

        public ProcessPickerForm(bool forExcludes, UiTheme theme)
        {
            _theme = theme ?? UiTheme.Detect();
            Text = forExcludes ? "选择始终直连的运行中进程" : "选择要走代理的运行中进程";
            AutoScaleMode = AutoScaleMode.Dpi;
            Size = new Size(800, 540);
            MinimumSize = new Size(600, 380);
            StartPosition = FormStartPosition.CenterParent;
            ShowInTaskbar = false;
            MinimizeBox = false;
            Font = _fonts.Body;
            BackColor = _theme.CanvasBg;
            ForeColor = _theme.TextPrimary;
            Icon = TrayApplicationContext.CreateBadgeIcon();
            _windowsDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows).TrimEnd('\\') + "\\";
            _apps = ConfigHelper.ListRunningApps();

            TableLayoutPanel root = new TableLayoutPanel();
            root.Dock = DockStyle.Fill;
            root.Padding = new Padding(16);
            root.ColumnCount = 1;
            root.RowCount = 3;
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            root.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            Controls.Add(root);

            TableLayoutPanel filterRow = new TableLayoutPanel();
            filterRow.Dock = DockStyle.Top;
            filterRow.AutoSize = true;
            filterRow.ColumnCount = 2;
            filterRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            filterRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            filterRow.Margin = new Padding(0, 0, 0, 12);
            root.Controls.Add(filterRow, 0, 0);

            _filterBox = new FluentTextBox(_theme, "输入进程名或路径关键词实时筛选（Ctrl+F）…", _fonts);
            _filterBox.Dock = DockStyle.Fill;
            _filterBox.Margin = new Padding(0, 0, 14, 0);
            _filterBox.Inner.TextChanged += delegate { FillList(); };
            filterRow.Controls.Add(_filterBox, 0, 0);

            _showSystemCheck = new CheckBox();
            _showSystemCheck.AutoSize = true;
            _showSystemCheck.Anchor = AnchorStyles.Left;
            _showSystemCheck.ForeColor = _theme.TextSecondary;
            _showSystemCheck.Text = "显示 Windows 系统目录进程";
            _showSystemCheck.CheckedChanged += delegate { FillList(); };
            filterRow.Controls.Add(_showSystemCheck, 1, 0);

            _listFrame = new DoubleBufferedPanel();
            _listFrame.Dock = DockStyle.Fill;
            _listFrame.Padding = new Padding(1);
            _listFrame.BackColor = _theme.Card;
            _listFrame.Paint += delegate (object s, PaintEventArgs pe)
            {
                using (Pen p = new Pen(_theme.Border, 1f))
                    pe.Graphics.DrawRectangle(p, 0, 0, _listFrame.Width - 1, _listFrame.Height - 1);
            };

            _list = new ModernListView(_theme, _fonts);
            _list.Dock = DockStyle.Fill;
            _list.IconProvider = delegate (ListViewItem item) { return _icons.GetIcon(((RunningApp)item.Tag).FilePath); };
            _list.Columns.Add("进程名", 210);
            _list.Columns.Add("实例", 64, HorizontalAlignment.Right);
            _list.Columns.Add("可执行文件路径", 460);
            _list.SelectedIndexChanged += delegate { _okButton.Enabled = _list.SelectedItems.Count > 0; };
            _list.ItemActivate += delegate { AcceptSelection(); };
            _list.ClientSizeChanged += delegate
            {
                _list.Columns[2].Width = Math.Max(200, _list.ClientSize.Width - _list.Columns[0].Width - _list.Columns[1].Width);
            };
            _listFrame.Controls.Add(_list);
            root.Controls.Add(_listFrame, 0, 1);

            TableLayoutPanel bottomRow = new TableLayoutPanel();
            bottomRow.Dock = DockStyle.Fill;
            bottomRow.AutoSize = true;
            bottomRow.ColumnCount = 3;
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomRow.Margin = new Padding(0, 12, 0, 0);
            root.Controls.Add(bottomRow, 0, 2);

            _byNameCheck = new CheckBox();
            _byNameCheck.AutoSize = true;
            _byNameCheck.Anchor = AnchorStyles.Left;
            _byNameCheck.ForeColor = _theme.TextSecondary;
            _byNameCheck.Text = "只按进程名匹配（不限安装路径）";
            bottomRow.Controls.Add(_byNameCheck, 0, 0);

            FluentButton cancelButton = new FluentButton("取消", ButtonVariant.Secondary, _theme, _fonts);
            cancelButton.Margin = new Padding(0, 0, 8, 0);
            cancelButton.Click += delegate { DialogResult = DialogResult.Cancel; Close(); };
            bottomRow.Controls.Add(cancelButton, 1, 0);

            _okButton = new FluentButton("添加所选", ButtonVariant.Primary, _theme, _fonts);
            _okButton.Padding = new Padding(16, 6, 16, 6);
            _okButton.UpdatePreferredWidth();
            _okButton.Click += delegate { AcceptSelection(); };
            bottomRow.Controls.Add(_okButton, 2, 0);

            HandleCreated += delegate { UiTheme.ApplyWindowChrome(this, _theme); };
            FillList();
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == (Keys.Control | Keys.F))
            {
                _filterBox.FocusInput(true);
                return true;
            }
            if (keyData == Keys.Escape)
            {
                DialogResult = DialogResult.Cancel;
                Close();
                return true;
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _icons.Dispose();
                _fonts.Dispose();
                if (Icon != null) Icon.Dispose();
            }
            base.Dispose(disposing);
        }

        private void FillList()
        {
            string filter = _filterBox.Text.Trim();
            _list.BeginUpdate();
            try
            {
                _list.Items.Clear();
                foreach (RunningApp app in _apps)
                {
                    if (!_showSystemCheck.Checked && app.FilePath.StartsWith(_windowsDir, StringComparison.OrdinalIgnoreCase)) continue;
                    if (filter.Length > 0 && app.FilePath.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    ListViewItem item = new ListViewItem(app.Name);
                    item.SubItems.Add(app.Count.ToString());
                    item.SubItems.Add(app.FilePath);
                    item.ToolTipText = app.FilePath;
                    item.Tag = app;
                    _list.Items.Add(item);
                }
            }
            finally
            {
                _list.EndUpdate();
            }
            _okButton.Enabled = false;
        }

        private void AcceptSelection()
        {
            foreach (ListViewItem item in _list.SelectedItems)
            {
                RunningApp app = (RunningApp)item.Tag;
                SelectedEntries.Add(_byNameCheck.Checked ? app.Name : app.FilePath);
            }
            if (SelectedEntries.Count == 0) return;
            DialogResult = DialogResult.OK;
            Close();
        }
    }

    internal sealed class ProbeResult
    {
        public bool Socks5Tcp;
        public bool UdpAssociate;
        public bool HttpProxy;
        public string EgressIp;
        public string EgressCountry;
        public string Error;
    }

    internal static class ConfigHelper
    {
        private static readonly Regex EndpointStrictRegex = new Regex(@"\A([^:\s]+):([0-9]+)\z");

        public static bool TrySplitEndpoint(string ep, out string host, out int port)
        {
            host = null;
            port = 0;
            if (string.IsNullOrEmpty(ep)) return false;
            Match m = EndpointStrictRegex.Match(ep);
            if (!m.Success) return false;
            string name = m.Groups[1].Value;
            UriHostNameType type = Uri.CheckHostName(name);
            if (Regex.IsMatch(name, @"\A[0-9.]+\z"))
            {
                if (type != UriHostNameType.IPv4 || name.Split('.').Length != 4) return false;
            }
            else if (type != UriHostNameType.Dns) return false;
            int p;
            if (!int.TryParse(m.Groups[2].Value, out p) || p < 1 || p > 65535)
                return false;
            host = name;
            port = p;
            return true;
        }

        private static bool HasCanonicalKeys(Dictionary<string, object> obj, out string error, params string[] names)
        {
            foreach (string key in obj.Keys)
            {
                foreach (string name in names)
                {
                    if (key != name && string.Equals(key, name, StringComparison.OrdinalIgnoreCase))
                    {
                        error = "字段名大小写不正确，应为 " + name;
                        return false;
                    }
                }
            }
            error = null;
            return true;
        }

        // 先确认至少存在 1 条规则且基本键名合规，保留 proxies[1..N] 槽位不被普通编辑破坏。
        private static bool TryReadPrimaryRule(string json, out Dictionary<string, object> root,
            out ArrayList proxies, out Dictionary<string, object> rule, out string error)
        {
            root = null;
            proxies = null;
            rule = null;
            if (string.IsNullOrWhiteSpace(json))
            {
                error = "配置内容不能为空。";
                return false;
            }
            try
            {
                root = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            }
            catch (Exception ex)
            {
                error = "JSON 语法错误或顶层不是对象: " + ex.Message;
                return false;
            }
            if (root == null)
            {
                error = "顶层 JSON 必须为对象。";
                return false;
            }
            if (!HasCanonicalKeys(root, out error, "bypassLan", "proxies", "excludes"))
                return false;
            if (root.ContainsKey("excludes") && !CopyStringList(root["excludes"], "excludes", null, out error))
                return false;
            proxies = root.ContainsKey("proxies") ? root["proxies"] as ArrayList : null;
            if (proxies == null || proxies.Count < 1)
            {
                error = "proxies 必须为至少包含 1 条规则的非空数组。";
                return false;
            }
            for (int i = 0; i < proxies.Count; i++)
            {
                Dictionary<string, object> item = proxies[i] as Dictionary<string, object>;
                if (item == null)
                {
                    error = "proxies[" + i + "] 不是有效的规则对象。";
                    return false;
                }
                if (!HasCanonicalKeys(item, out error, "id", "enabled", "includeChildren", "socks5ProxyEndpoint",
                    "appNames", "supportedProtocols", "supportedAddressFamilies"))
                {
                    if (i > 0) error = "proxies[" + i + "]: " + error;
                    return false;
                }
            }
            rule = (Dictionary<string, object>)proxies[0];
            return true;
        }

        private static bool TryReadSingleRule(string json, out Dictionary<string, object> root,
            out Dictionary<string, object> rule, out string error)
        {
            ArrayList proxies;
            return TryReadPrimaryRule(json, out root, out proxies, out rule, out error);
        }

        public static string ExtractPrimaryEndpoint(string json)
        {
            Dictionary<string, object> root, rule;
            string error;
            if (!TryReadSingleRule(json, out root, out rule, out error)) return null;
            return rule.ContainsKey("socks5ProxyEndpoint") ? rule["socks5ProxyEndpoint"] as string : null;
        }

        public static bool ValidateAppConfigJson(string json, out string primaryEndpoint, out string error)
        {
            return ValidateSingleRuleJson(json, Program.GetLauncherPath(), out primaryEndpoint, out error);
        }

        public static bool ValidateSingleRuleJson(string json, string launcherPath, out string primaryEndpoint, out string error)
        {
            primaryEndpoint = null;
            Dictionary<string, object> root, primaryRule;
            ArrayList proxies;
            if (!TryReadPrimaryRule(json, out root, out proxies, out primaryRule, out error))
                return false;
            if (!root.ContainsKey("bypassLan") || !(root["bypassLan"] is bool) || !(bool)root["bypassLan"])
            {
                error = "bypassLan 必须为布尔值 true。";
                return false;
            }

            HashSet<string> seenAcrossRules = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            string firstEp = null;

            for (int idx = 0; idx < proxies.Count; idx++)
            {
                Dictionary<string, object> rule = (Dictionary<string, object>)proxies[idx];
                string prefix = idx == 0 ? "" : ("proxies[" + idx + "]: ");

                if (rule.ContainsKey("enabled") && rule["enabled"] != null)
                {
                    if (!(rule["enabled"] is bool) || !(bool)rule["enabled"])
                    {
                        error = prefix + "enabled 必须缺省、为 null 或布尔值 true。";
                        return false;
                    }
                }
                if (!rule.ContainsKey("includeChildren") || !(rule["includeChildren"] is bool) || !(bool)rule["includeChildren"])
                {
                    error = prefix + "includeChildren 必须为布尔值 true。";
                    return false;
                }
                if (!rule.ContainsKey("socks5ProxyEndpoint") || !(rule["socks5ProxyEndpoint"] is string))
                {
                    error = prefix + "socks5ProxyEndpoint 必须为字符串。";
                    return false;
                }
                string ep = (string)rule["socks5ProxyEndpoint"];
                string h;
                int p;
                if (!TrySplitEndpoint(ep, out h, out p))
                {
                    error = prefix + string.Format("socks5ProxyEndpoint '{0}' 格式无效（需为无空白的 IPv4或域名:端口）。", ep);
                    return false;
                }
                if (idx == 0) firstEp = ep;

                if (!rule.ContainsKey("appNames") || !(rule["appNames"] is ArrayList) || ((ArrayList)rule["appNames"]).Count == 0)
                {
                    error = prefix + "appNames 必须为非空字符串数组。";
                    return false;
                }
                ArrayList apps = (ArrayList)rule["appNames"];
                bool hasLauncher = (idx > 0) || string.IsNullOrEmpty(launcherPath);
                HashSet<string> ruleUnique = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                for (int j = 0; j < apps.Count; j++)
                {
                    string appStr = apps[j] as string;
                    if (appStr == null || string.IsNullOrWhiteSpace(appStr))
                    {
                        error = prefix + "appNames 包含非字符串或空白项。";
                        return false;
                    }
                    if (idx == 0 && !string.IsNullOrEmpty(launcherPath) && string.Equals(appStr, launcherPath, StringComparison.OrdinalIgnoreCase))
                    {
                        hasLauncher = true;
                    }
                    if (seenAcrossRules.Contains(appStr))
                    {
                        error = prefix + "appNames 中的 '" + appStr + "' 与其他代理规则冲突。";
                        return false;
                    }
                    ruleUnique.Add(appStr);
                }
                foreach (string u in ruleUnique) seenAcrossRules.Add(u);
                if (!hasLauncher)
                {
                    error = "appNames 中必须包含启动壳 " + launcherPath;
                    return false;
                }

                if (rule.ContainsKey("supportedProtocols"))
                {
                    ArrayList protos = rule["supportedProtocols"] as ArrayList;
                    if (protos == null)
                    {
                        error = prefix + "supportedProtocols 必须为字符串数组。";
                        return false;
                    }
                    bool hasTcp = false, hasUdp = false;
                    for (int k = 0; k < protos.Count; k++)
                    {
                        string pv = protos[k] as string;
                        if (pv == null)
                        {
                            error = prefix + "supportedProtocols 包含非字符串元素。";
                            return false;
                        }
                        if (string.Equals(pv, "TCP", StringComparison.OrdinalIgnoreCase)) hasTcp = true;
                        if (string.Equals(pv, "UDP", StringComparison.OrdinalIgnoreCase)) hasUdp = true;
                    }
                    if (!hasTcp || !hasUdp)
                    {
                        error = prefix + "supportedProtocols 必须同时包含 TCP 与 UDP。";
                        return false;
                    }
                }

                ArrayList addrFams = rule.ContainsKey("supportedAddressFamilies") ? (rule["supportedAddressFamilies"] as ArrayList) : null;
                if (addrFams == null || addrFams.Count != 1 || !(addrFams[0] is string) || !string.Equals((string)addrFams[0], "IPv4", StringComparison.OrdinalIgnoreCase))
                {
                    error = prefix + "supportedAddressFamilies 必须固定为 [\"IPv4\"] 以防 IPv6 泄漏。";
                    return false;
                }
            }

            primaryEndpoint = firstEp;
            return true;
        }

        public static string GetRouteLauncherPath(int port, string baseLauncherPath)
        {
            string dir = Path.GetDirectoryName(baseLauncherPath);
            return Path.Combine(Path.Combine(dir ?? "", "routes"), "xq-tun-run-" + port + ".exe");
        }

        public static bool TryFindDedicatedRouteSlot(string json, int port, string baseLauncherPath, out string endpoint, out string launcherPath)
        {
            endpoint = null;
            launcherPath = null;
            Dictionary<string, object> root, firstRule;
            ArrayList proxies;
            string err;
            if (!TryReadPrimaryRule(json, out root, out proxies, out firstRule, out err)) return false;
            string expectedSlotExe = GetRouteLauncherPath(port, baseLauncherPath);
            for (int i = 0; i < proxies.Count; i++)
            {
                Dictionary<string, object> rule = proxies[i] as Dictionary<string, object>;
                if (rule == null) continue;
                string ep = rule.ContainsKey("socks5ProxyEndpoint") ? rule["socks5ProxyEndpoint"] as string : null;
                string h;
                int p;
                if (!TrySplitEndpoint(ep, out h, out p) || p != port) continue;
                ArrayList apps = rule.ContainsKey("appNames") ? rule["appNames"] as ArrayList : null;
                if (apps == null) continue;
                foreach (object a in apps)
                {
                    string s = a as string;
                    if (s != null && string.Equals(s, expectedSlotExe, StringComparison.OrdinalIgnoreCase))
                    {
                        endpoint = ep;
                        launcherPath = expectedSlotExe;
                        return true;
                    }
                }
            }
            return false;
        }

        public static bool TryFindRouteLauncher(string json, int port, string baseLauncherPath, out string endpoint, out string launcherPath)
        {
            if (TryFindDedicatedRouteSlot(json, port, baseLauncherPath, out endpoint, out launcherPath))
                return true;
            Dictionary<string, object> root, firstRule;
            ArrayList proxies;
            string err;
            if (!TryReadPrimaryRule(json, out root, out proxies, out firstRule, out err)) return false;
            string primaryEp = firstRule.ContainsKey("socks5ProxyEndpoint") ? firstRule["socks5ProxyEndpoint"] as string : null;
            string ph;
            int pp;
            if (TrySplitEndpoint(primaryEp, out ph, out pp) && pp == port)
            {
                endpoint = primaryEp;
                launcherPath = baseLauncherPath;
                return true;
            }
            return false;
        }

        public static bool TryMergeRouteSlots(string json, RoutesConfig routesCfg, string baseLauncherPath, out string updatedJson, out bool changed, out string error)
        {
            updatedJson = null;
            changed = false;
            error = null;
            Dictionary<string, object> root, primaryRule;
            ArrayList proxies;
            if (!TryReadPrimaryRule(json, out root, out proxies, out primaryRule, out error))
                return false;

            ArrayList newProxies = new ArrayList();
            newProxies.Add(primaryRule);
            for (int i = 1; i < proxies.Count; i++)
            {
                Dictionary<string, object> r = proxies[i] as Dictionary<string, object>;
                if (r == null) continue;
                string rid = r.ContainsKey("id") ? (r["id"] as string) : "";
                if (rid == null || !Regex.IsMatch(rid, @"^(xq-slot-|xq-direct-)[0-9]+$"))
                    newProxies.Add(r);
            }

            HashSet<int> seenPorts = new HashSet<int>();
            if (routesCfg != null && routesCfg.Routes != null)
            {
                foreach (RouteEntry entry in routesCfg.Routes)
                {
                    if (!seenPorts.Add(entry.Port)) continue;
                    string slotExe = GetRouteLauncherPath(entry.Port, baseLauncherPath);
                    string prefix = string.Equals(entry.Mode, "direct", StringComparison.OrdinalIgnoreCase) ? "xq-direct-" : "xq-slot-";
                    Dictionary<string, object> slotRule = new Dictionary<string, object>();
                    slotRule["id"] = prefix + entry.Port;
                    slotRule["enabled"] = true;
                    ArrayList slotApps = new ArrayList();
                    slotApps.Add(slotExe);
                    slotRule["appNames"] = slotApps;
                    slotRule["includeChildren"] = true;
                    slotRule["socks5ProxyEndpoint"] = "127.0.0.1:" + entry.Port;
                    slotRule["socks5Transport"] = "TCP";
                    ArrayList protos = new ArrayList();
                    protos.Add("TCP");
                    protos.Add("UDP");
                    slotRule["supportedProtocols"] = protos;
                    ArrayList fams = new ArrayList();
                    fams.Add("IPv4");
                    slotRule["supportedAddressFamilies"] = fams;
                    newProxies.Add(slotRule);
                }
            }
            root["proxies"] = newProxies;

            ArrayList excludes = root.ContainsKey("excludes") && root["excludes"] is ArrayList
                ? (ArrayList)root["excludes"]
                : new ArrayList();
            string[] reqExcludes = new[] { "karingService.exe", "karing.exe", "verge-mihomo.exe", "verge-mihomo-alpha.exe", "mihomo.exe", "clash-verge.exe", "xray.exe", "v2rayN.exe" };
            foreach (string ex in reqExcludes) EditEntry(excludes, ex, true);
            root["excludes"] = excludes;

            string candidate = FormatJsonIndented(root);
            string ep;
            if (!ValidateSingleRuleJson(candidate, baseLauncherPath, out ep, out error))
                return false;

            string oldNorm = FormatJsonIndented(new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json));
            changed = !string.Equals(oldNorm, candidate, StringComparison.Ordinal);
            updatedJson = candidate;
            return true;
        }

        public static bool SyncRouteLaunchers(RoutesConfig routesCfg, string baseLauncherPath, out string error)
        {
            error = null;
            try
            {
                if (!File.Exists(baseLauncherPath))
                {
                    error = "主启动壳不存在: " + baseLauncherPath;
                    return false;
                }
                string routeDir = Path.Combine(Path.GetDirectoryName(baseLauncherPath) ?? "", "routes");
                Directory.CreateDirectory(routeDir);
                byte[] baseBytes = File.ReadAllBytes(baseLauncherPath);
                if (routesCfg != null && routesCfg.Routes != null)
                {
                    foreach (RouteEntry entry in routesCfg.Routes)
                    {
                        string dst = GetRouteLauncherPath(entry.Port, baseLauncherPath);
                        bool needCopy = !File.Exists(dst);
                        if (!needCopy)
                        {
                            byte[] existing = File.ReadAllBytes(dst);
                            if (existing.Length != baseBytes.Length) needCopy = true;
                            else
                            {
                                for (int i = 0; i < baseBytes.Length; i++)
                                {
                                    if (existing[i] != baseBytes[i]) { needCopy = true; break; }
                                }
                            }
                        }
                        if (needCopy) File.Copy(baseLauncherPath, dst, true);
                    }
                }
                return true;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
        }

        private static void AppendEscapedJsonString(StringBuilder sb, string s)
        {
            sb.Append('"');
            if (s != null)
            {
                for (int i = 0; i < s.Length; i++)
                {
                    char c = s[i];
                    switch (c)
                    {
                        case '"': sb.Append("\\\""); break;
                        case '\\': sb.Append("\\\\"); break;
                        case '\b': sb.Append("\\b"); break;
                        case '\f': sb.Append("\\f"); break;
                        case '\n': sb.Append("\\n"); break;
                        case '\r': sb.Append("\\r"); break;
                        case '\t': sb.Append("\\t"); break;
                        default:
                            if (c < 0x20)
                                sb.AppendFormat("\\u{0:x4}", (int)c);
                            else
                                sb.Append(c);
                            break;
                    }
                }
            }
            sb.Append('"');
        }

        private static void WriteJsonIndented(StringBuilder sb, object val, int indent)
        {
            if (val == null)
            {
                sb.Append("null");
                return;
            }
            if (val is bool)
            {
                sb.Append(((bool)val) ? "true" : "false");
                return;
            }
            string strVal = val as string;
            if (strVal != null)
            {
                AppendEscapedJsonString(sb, strVal);
                return;
            }
            IDictionary<string, object> dict = val as IDictionary<string, object>;
            if (dict != null)
            {
                if (dict.Count == 0)
                {
                    sb.Append("{}");
                    return;
                }
                sb.Append("{\r\n");
                int idx = 0;
                int childIndent = indent + 2;
                foreach (KeyValuePair<string, object> kv in dict)
                {
                    sb.Append(' ', childIndent);
                    AppendEscapedJsonString(sb, kv.Key);
                    sb.Append(": ");
                    WriteJsonIndented(sb, kv.Value, childIndent);
                    idx++;
                    if (idx < dict.Count) sb.Append(',');
                    sb.Append("\r\n");
                }
                sb.Append(' ', indent);
                sb.Append('}');
                return;
            }
            IList list = val as IList;
            if (list != null)
            {
                if (list.Count == 0)
                {
                    sb.Append("[]");
                    return;
                }
                sb.Append("[\r\n");
                int childIndent = indent + 2;
                for (int i = 0; i < list.Count; i++)
                {
                    sb.Append(' ', childIndent);
                    WriteJsonIndented(sb, list[i], childIndent);
                    if (i < list.Count - 1) sb.Append(',');
                    sb.Append("\r\n");
                }
                sb.Append(' ', indent);
                sb.Append(']');
                return;
            }
            sb.Append(Convert.ToString(val, System.Globalization.CultureInfo.InvariantCulture));
        }

        public static string FormatJsonIndented(object root)
        {
            StringBuilder sb = new StringBuilder(512);
            WriteJsonIndented(sb, root, 0);
            return sb.ToString();
        }

        public static bool TryFormatAppConfigJson(string json, out string formattedJson, out string error)
        {
            formattedJson = null;
            error = null;
            if (string.IsNullOrWhiteSpace(json))
            {
                error = "配置内容不能为空。";
                return false;
            }
            Dictionary<string, object> root;
            try
            {
                root = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            }
            catch (Exception ex)
            {
                error = "JSON 语法错误或顶层不是对象: " + ex.Message;
                return false;
            }
            if (root == null)
            {
                error = "顶层 JSON 必须为对象。";
                return false;
            }
            formattedJson = FormatJsonIndented(root);
            return true;
        }

        public static List<string> NormalizeDroppedPaths(string[] droppedPaths)
        {
            List<string> result = new List<string>();
            if (droppedPaths == null || droppedPaths.Length == 0) return result;
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string raw in droppedPaths)
            {
                if (string.IsNullOrWhiteSpace(raw)) continue;
                string item = raw.Trim();
                try
                {
                    if (Directory.Exists(item))
                        item = item.TrimEnd('\\', '/') + @"\**";
                }
                catch { }
                if (seen.Add(item)) result.Add(item);
            }
            return result;
        }

        public static bool TryReplacePrimaryEndpoint(string json, string newEndpoint, out string updatedJson, out string error)
        {
            updatedJson = null;
            error = null;
            string h;
            int p;
            if (!TrySplitEndpoint(newEndpoint, out h, out p))
            {
                error = "新代理地址格式无效: " + newEndpoint;
                return false;
            }

            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error))
                return false;

            rule["socks5ProxyEndpoint"] = newEndpoint;
            string candidate = FormatJsonIndented(root);
            string validatedEp;
            if (!ValidateAppConfigJson(candidate, out validatedEp, out error))
                return false;

            updatedJson = candidate;
            return true;
        }

        public static bool TryAddAppToFirstRule(string json, string exePath, out string updatedJson, out string error)
        {
            updatedJson = null;
            error = null;
            if (string.IsNullOrWhiteSpace(exePath))
            {
                error = "程序路径不能为空。";
                return false;
            }

            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error))
                return false;
            if (!rule.ContainsKey("appNames") &&
                string.Equals(exePath, Program.GetLauncherPath(), StringComparison.OrdinalIgnoreCase))
                rule["appNames"] = new ArrayList();

            ArrayList apps = rule.ContainsKey("appNames") ? rule["appNames"] as ArrayList : null;
            if (apps == null)
            {
                error = "appNames 必须为字符串数组。";
                return false;
            }

            bool changed = EditEntry(apps, exePath, true);
            return TryFinishEdit(json, root, changed, out updatedJson, out error);
        }

        // 读出代理程序与排除列表，供配置窗按行显示
        public static bool TryReadEntryLists(string json, out List<string> apps, out List<string> excludes, out string error)
        {
            apps = new List<string>();
            excludes = new List<string>();
            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error)) return false;
            if (root.ContainsKey("excludes"))
                foreach (string entry in (ArrayList)root["excludes"]) excludes.Add(entry);
            return !rule.ContainsKey("appNames") || CopyStringList(rule["appNames"], "appNames", apps, out error);
        }

        private static bool CopyStringList(object value, string name, List<string> target, out string error)
        {
            error = null;
            ArrayList list = value as ArrayList;
            if (list == null)
            {
                error = name + " 必须为字符串数组。";
                return false;
            }
            foreach (object item in list)
            {
                string text = item as string;
                if (string.IsNullOrWhiteSpace(text))
                {
                    error = name + " 包含非字符串或空白项。";
                    return false;
                }
                if (target != null) target.Add(text);
            }
            return true;
        }

        // 旧配置可能存有仅大小写不同的重复项。移除时一次删净，添加时仍保持幂等。
        private static bool EditEntry(ArrayList items, string entry, bool add)
        {
            int before = items.Count;
            for (int i = items.Count - 1; i >= 0; i--)
            {
                if (!string.Equals(items[i] as string, entry, StringComparison.OrdinalIgnoreCase)) continue;
                if (add) return false;
                items.RemoveAt(i);
            }
            if (add) items.Add(entry);
            return items.Count != before;
        }

        // 与 TryAddAppToFirstRule 一样，编辑结果须通过完整校验才交还；没有改动时原样返回
        private static bool TryFinishEdit(string json, Dictionary<string, object> root, bool changed, out string updatedJson, out string error)
        {
            updatedJson = null;
            string candidate = changed ? FormatJsonIndented(root) : json;
            string ep;
            if (!ValidateAppConfigJson(candidate, out ep, out error)) return false;
            updatedJson = candidate;
            return true;
        }

        public static bool TryRemoveAppFromFirstRule(string json, string entry, out string updatedJson, out string error)
        {
            updatedJson = null;
            if (string.Equals(entry, Program.GetLauncherPath(), StringComparison.OrdinalIgnoreCase))
            {
                error = "不能移除透明代理启动壳。";
                return false;
            }
            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error)) return false;
            ArrayList apps = rule.ContainsKey("appNames") ? rule["appNames"] as ArrayList : null;
            if (apps == null)
            {
                error = "appNames 必须为字符串数组。";
                return false;
            }
            bool changed = EditEntry(apps, entry, false);
            return TryFinishEdit(json, root, changed, out updatedJson, out error);
        }

        public static bool TryAddExclude(string json, string entry, out string updatedJson, out string error)
        {
            return TryEditExcludes(json, entry, true, out updatedJson, out error);
        }

        public static bool TryRemoveExclude(string json, string entry, out string updatedJson, out string error)
        {
            return TryEditExcludes(json, entry, false, out updatedJson, out error);
        }

        private static bool TryEditExcludes(string json, string entry, bool add, out string updatedJson, out string error)
        {
            updatedJson = null;
            if (string.IsNullOrWhiteSpace(entry))
            {
                error = "条目不能为空。";
                return false;
            }
            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error)) return false;
            ArrayList items = root.ContainsKey("excludes") ? (ArrayList)root["excludes"] : new ArrayList();
            bool changed = EditEntry(items, entry, add);
            if (changed) root["excludes"] = items;
            return TryFinishEdit(json, root, changed, out updatedJson, out error);
        }

        // 列表“类型”一栏的文字。条目含 \ 或 / 时按路径匹配，否则按进程名匹配
        public static string DescribeEntry(string entry, bool isLauncher)
        {
            if (isLauncher) return "启动壳（必需）";
            string path = entry.Replace('/', '\\');
            if (path.IndexOf('\\') < 0) return "进程名";
            if (path.IndexOfAny(new[] { '*', '?' }) >= 0)
                return path.EndsWith(@"\**", StringComparison.Ordinal) ? "文件夹（含子目录）" : "通配模式";
            try
            {
                if (File.Exists(path)) return "程序文件";
                if (path.EndsWith("\\", StringComparison.Ordinal) || Directory.Exists(path)) return "文件夹（路径片段）";
            }
            catch { }
            return path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? "程序文件（不存在）" : "路径片段";
        }

        private static readonly string[] ShellHostNames = { "cmd", "powershell", "pwsh", "wt", "windowsterminal", "openconsole", "bash", "wsl", "explorer", "svchost" };

        // 条目会命中哪个终端或系统宿主进程，不会命中时返回 null。
        // 代理列表里的进程名须与整个文件名相同；排除列表里的名称只要被文件名包含就算命中
        public static string FindShellHostMatch(string entry, bool substringMatch)
        {
            if (string.IsNullOrWhiteSpace(entry)) return null;
            string name = entry.Trim().Replace('/', '\\');
            bool isPath = name.IndexOf('\\') >= 0;
            if (isPath) name = name.Substring(name.LastIndexOf('\\') + 1);
            if (name.Length == 0 || (isPath && (name == "*" || name == "**"))) return null;
            Regex pattern = null;
            if (name.IndexOfAny(new[] { '*', '?' }) >= 0)
            {
                string glob = Regex.Escape(Regex.Replace(name, @"\*+", "*")).Replace(@"\*", ".*").Replace(@"\?", ".");
                if (!substringMatch || isPath) glob = @"\A" + glob + @"\z";
                pattern = new Regex(glob, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
            }
            foreach (string shell in ShellHostNames)
            {
                string file = shell + ".exe";
                if (pattern != null)
                {
                    if (pattern.IsMatch(file) || pattern.IsMatch(shell)) return file;
                    continue;
                }
                bool hit = (substringMatch && !isPath)
                    ? file.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0
                    : string.Equals(name, file, StringComparison.OrdinalIgnoreCase) || string.Equals(name, shell, StringComparison.OrdinalIgnoreCase);
                if (hit) return file;
            }
            return null;
        }

        // 文件夹范围是否过大：整个盘，或 Windows 系统目录及其子目录
        public static bool IsBroadFolder(string folder)
        {
            if (string.IsNullOrWhiteSpace(folder)) return false;
            folder = folder.Trim().Replace('/', '\\');
            if (folder.EndsWith(@"\**", StringComparison.Ordinal) || folder.EndsWith(@"\*", StringComparison.Ordinal))
                folder = folder.TrimEnd('*');
            else if (folder.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || folder.IndexOf('\\') < 0)
                return false;
            try
            {
                string full = Path.GetFullPath(folder).TrimEnd('\\') + "\\";
                string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows).TrimEnd('\\') + "\\";
                return full.Length <= 3 || full.StartsWith(windows, StringComparison.OrdinalIgnoreCase);
            }
            catch
            {
                return false;
            }
        }

        // 当前运行中的进程，按可执行文件路径归并；读不到路径的进程（多为系统进程）不列出
        public static List<RunningApp> ListRunningApps()
        {
            Dictionary<string, RunningApp> byPath = new Dictionary<string, RunningApp>(StringComparer.OrdinalIgnoreCase);
            foreach (Process process in Process.GetProcesses())
            {
                try
                {
                    string path = QueryProcessPath(process.Id);
                    if (string.IsNullOrEmpty(path)) continue;
                    RunningApp app;
                    if (!byPath.TryGetValue(path, out app))
                    {
                        app = new RunningApp();
                        app.Name = Path.GetFileName(path);
                        app.FilePath = path;
                        byPath[path] = app;
                    }
                    app.Count++;
                }
                catch { }
                finally
                {
                    process.Dispose();
                }
            }
            List<RunningApp> apps = new List<RunningApp>(byPath.Values);
            apps.Sort(delegate (RunningApp a, RunningApp b) { return string.Compare(a.Name, b.Name, StringComparison.OrdinalIgnoreCase); });
            return apps;
        }

        private static string QueryProcessPath(int processId)
        {
            IntPtr handle = NativeMethods.OpenProcess(0x1000 /* PROCESS_QUERY_LIMITED_INFORMATION */, false, processId);
            if (handle == IntPtr.Zero) return null;
            try
            {
                StringBuilder buffer = new StringBuilder(1024);
                int size = buffer.Capacity;
                return NativeMethods.QueryFullProcessImageName(handle, 0, buffer, ref size) ? buffer.ToString(0, size) : null;
            }
            finally
            {
                NativeMethods.CloseHandle(handle);
            }
        }

        public static bool ValidateLiveLauncherConfig(string configPath, string launcherPath, out string matchedEndpoint, out string error)
        {
            matchedEndpoint = null;
            error = null;
            if (!File.Exists(configPath))
            {
                error = "配置文件不存在: " + configPath;
                return false;
            }
            string json;
            try
            {
                json = File.ReadAllText(configPath, Encoding.UTF8);
            }
            catch (Exception ex)
            {
                error = "读取配置文件失败: " + ex.Message;
                return false;
            }
            return ValidateSingleRuleJson(json, launcherPath, out matchedEndpoint, out error);
        }

        private static int RemainingMs(Stopwatch clock, int timeoutMs)
        {
            long remaining = timeoutMs - clock.ElapsedMilliseconds;
            if (remaining <= 0) throw new System.TimeoutException("SOCKS5 握手超时");
            return (int)remaining;
        }

        private static byte[] ReadSocksBytes(NetworkStream stream, int count, Stopwatch clock, int timeoutMs)
        {
            byte[] buffer = new byte[count];
            int offset = 0;
            while (offset < count)
            {
                stream.ReadTimeout = RemainingMs(clock, timeoutMs);
                int read = stream.Read(buffer, offset, count - offset);
                if (read == 0) throw new EndOfStreamException("SOCKS5 响应不完整");
                offset += read;
            }
            return buffer;
        }

        // 连接、认证和命令共用一次握手的超时预算。CONNECT 之后由 TLS 接手，不能多读或少读。
        internal static bool SendSocksRequest(TcpClient client, string host, int port, int timeoutMs,
                                              byte[] request, ProbeResult res)
        {
            Stopwatch clock = Stopwatch.StartNew();
            IAsyncResult ar = client.BeginConnect(host, port, null, null);
            using (WaitHandle wait = ar.AsyncWaitHandle)
            {
                if (!wait.WaitOne(RemainingMs(clock, timeoutMs))) throw new System.TimeoutException("TCP 连接超时");
                client.EndConnect(ar);
            }
            NetworkStream stream = client.GetStream();
            stream.WriteTimeout = RemainingMs(clock, timeoutMs);
            stream.Write(new byte[] { 5, 1, 0 }, 0, 3);
            byte[] auth = ReadSocksBytes(stream, 2, clock, timeoutMs);
            if (auth[0] != 5 || auth[1] != 0) throw new IOException("SOCKS5 无认证握手被拒绝");
            res.Socks5Tcp = true;

            stream.WriteTimeout = RemainingMs(clock, timeoutMs);
            stream.Write(request, 0, request.Length);
            byte[] header = ReadSocksBytes(stream, 4, clock, timeoutMs);
            if (header[0] != 5 || header[1] != 0 || header[2] != 0) return false;
            int length;
            switch (header[3])
            {
                case 1: length = 4; break;
                case 4: length = 16; break;
                case 3:
                    length = ReadSocksBytes(stream, 1, clock, timeoutMs)[0];
                    if (length == 0) return false;
                    break;
                default: return false;
            }
            ReadSocksBytes(stream, length + 2, clock, timeoutMs);
            return true;
        }

        // 打开终端前只看 SOCKS5 TCP 与 UDP ASSOCIATE。这次探测在 UI 线程上，跳过用不到的 HTTP 混合端口探测。
        public static ProbeResult ProbeForShell(string host, int port)
        {
            return ProbeLocalCapabilities(host, port, 2000, false);
        }

        public static ProbeResult ProbeLocalCapabilities(string host, int port, int timeoutMs, bool probeHttp = true)
        {
            ProbeResult res = new ProbeResult();
            try
            {
                using (TcpClient c1 = new TcpClient())
                {
                    byte[] udpReq = new byte[] { 0x05, 0x03, 0x00, 0x01, 0, 0, 0, 0, 0, 0 };
                    res.UdpAssociate = SendSocksRequest(c1, host, port, timeoutMs, udpReq, res);
                    if (!res.UdpAssociate) res.Error = "UDP ASSOCIATE 不支持或被拒绝";
                }
            }
            catch (Exception ex)
            {
                res.Error = ex.Message;
            }
            // 调用方不需要、连不上或不是 SOCKS5 时不再探测；UDP ASSOCIATE 失败不影响 HTTP 混合端口的判断。
            if (!res.Socks5Tcp || !probeHttp) return res;

            // 轻量探测同一端口是否支持 HTTP 代理 (混合端口 vs 纯 SOCKS5)
            int httpTimeout = Math.Min(timeoutMs, 1000);
            try
            {
                using (TcpClient ch = new TcpClient())
                {
                    IAsyncResult arh = ch.BeginConnect(host, port, null, null);
                    using (WaitHandle wh = arh.AsyncWaitHandle)
                    {
                        if (wh.WaitOne(httpTimeout))
                        {
                            ch.EndConnect(arh);
                            NetworkStream sh = ch.GetStream();
                            sh.ReadTimeout = httpTimeout;
                            sh.WriteTimeout = httpTimeout;
                            byte[] req = Encoding.ASCII.GetBytes("CONNECT 127.0.0.1:1 HTTP/1.1\r\nHost: 127.0.0.1:1\r\n\r\n");
                            sh.Write(req, 0, req.Length);
                            byte[] hbuf = new byte[16];
                            int hr = sh.Read(hbuf, 0, hbuf.Length);
                            if (hr >= 7 && Encoding.ASCII.GetString(hbuf, 0, 7) == "HTTP/1.")
                                res.HttpProxy = true;
                        }
                    }
                }
            }
            catch { }
            return res;
        }

        private static readonly Dictionary<string, string> CountryNamesZh = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            { "US", "美国" }, { "SG", "新加坡" }, { "JP", "日本" }, { "HK", "中国香港" }, { "TW", "中国台湾" },
            { "MO", "中国澳门" }, { "CN", "中国" }, { "GB", "英国" }, { "UK", "英国" }, { "DE", "德国" },
            { "NL", "荷兰" }, { "KR", "韩国" }, { "FR", "法国" }, { "CA", "加拿大" }, { "AU", "澳大利亚" },
            { "CH", "瑞士" }, { "SE", "瑞典" }, { "NO", "挪威" }, { "FI", "芬兰" }, { "DK", "丹麦" },
            { "IE", "爱尔兰" }, { "IT", "意大利" }, { "ES", "西班牙" }, { "PT", "葡萄牙" }, { "AT", "奥地利" },
            { "BE", "比利时" }, { "PL", "波兰" }, { "CZ", "捷克" }, { "RO", "罗马尼亚" }, { "HU", "匈牙利" },
            { "BG", "保加利亚" }, { "LU", "卢森堡" }, { "RU", "俄罗斯" }, { "UA", "乌克兰" }, { "TR", "土耳其" },
            { "AE", "阿联酋" }, { "IL", "以色列" }, { "IN", "印度" }, { "MY", "马来西亚" }, { "TH", "泰国" },
            { "VN", "越南" }, { "PH", "菲律宾" }, { "ID", "印度尼西亚" }, { "BR", "巴西" }, { "AR", "阿根廷" },
            { "MX", "墨西哥" }, { "CL", "智利" }, { "NZ", "新西兰" }, { "ZA", "南非" }, { "T1", "Tor" }
        };

        public static void ParseCloudflareTrace(string body, out string ip, out string countryCode)
        {
            ip = null;
            countryCode = null;
            if (string.IsNullOrWhiteSpace(body)) return;
            string[] lines = body.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            foreach (string raw in lines)
            {
                string line = raw.Trim();
                if (line.StartsWith("ip=", StringComparison.OrdinalIgnoreCase))
                {
                    ip = line.Substring(3).Trim();
                }
                else if (line.StartsWith("loc=", StringComparison.OrdinalIgnoreCase))
                {
                    string loc = line.Substring(4).Trim().ToUpperInvariant();
                    if (loc.Length == 2 && loc != "XX") countryCode = loc;
                }
            }
            if (string.IsNullOrEmpty(ip) && lines.Length > 0 && lines[0].IndexOf('=') < 0)
            {
                ip = lines[0].Trim();
            }
            if (!string.IsNullOrEmpty(ip))
            {
                IPAddress parsedIp;
                if (!IPAddress.TryParse(ip, out parsedIp))
                    ip = null;
            }
        }

        public static string FormatCountryLabel(string countryCode)
        {
            if (string.IsNullOrWhiteSpace(countryCode)) return null;
            string code = countryCode.Trim().ToUpperInvariant();
            string zh;
            if (CountryNamesZh.TryGetValue(code, out zh))
                return code + " · " + zh;
            try
            {
                RegionInfo info = new RegionInfo(code);
                if (!string.IsNullOrEmpty(info.DisplayName))
                    return code + " · " + info.DisplayName;
            }
            catch { }
            return code;
        }

        public static bool TryParseHttpResponseBody(string rawHttp, out int statusCode, out string body)
        {
            statusCode = 0;
            body = null;
            if (string.IsNullOrEmpty(rawHttp)) return false;
            int headerEnd = rawHttp.IndexOf("\r\n\r\n", StringComparison.Ordinal);
            int sepLen = 4;
            if (headerEnd < 0)
            {
                headerEnd = rawHttp.IndexOf("\n\n", StringComparison.Ordinal);
                sepLen = 2;
            }
            if (headerEnd < 0) return false;
            string headers = rawHttp.Substring(0, headerEnd);
            int firstLineEnd = headers.IndexOfAny(new[] { '\r', '\n' });
            string statusLine = firstLineEnd >= 0 ? headers.Substring(0, firstLineEnd) : headers;
            Match m = Regex.Match(statusLine, @"\AHTTP/\d+(?:\.\d+)?\s+(\d{3})(?:\s|\z)", RegexOptions.IgnoreCase);
            if (!m.Success || !int.TryParse(m.Groups[1].Value, out statusCode))
                return false;
            body = rawHttp.Substring(headerEnd + sepLen).Trim();
            return statusCode == 200;
        }

        public static ProbeResult ProbeSocks5AndEgress(string host, int port, int timeoutMs)
        {
            ProbeResult res = ProbeLocalCapabilities(host, port, timeoutMs);
            if (!res.Socks5Tcp)
                return res;

            res.Error = null;
            try
            {
                // 2. Query egress public IP and country via SOCKS5 CONNECT -> icanhazip.com:443/cdn-cgi/trace
                using (TcpClient c2 = new TcpClient())
                {
                    string targetHost = "icanhazip.com";
                    byte[] hostBytes = Encoding.ASCII.GetBytes(targetHost);
                    byte[] connReq = new byte[7 + hostBytes.Length];
                    connReq[0] = 0x05;
                    connReq[1] = 0x01; // CONNECT
                    connReq[2] = 0x00;
                    connReq[3] = 0x03; // DOMAINNAME
                    connReq[4] = (byte)hostBytes.Length;
                    Buffer.BlockCopy(hostBytes, 0, connReq, 5, hostBytes.Length);
                    connReq[5 + hostBytes.Length] = 0x01; // port 443 = 0x01BB
                    connReq[6 + hostBytes.Length] = 0xBB;
                    if (!SendSocksRequest(c2, host, port, timeoutMs, connReq, res))
                    {
                        res.Error = "SOCKS5 CONNECT icanhazip.com:443 失败";
                        return res;
                    }

                    NetworkStream s2 = c2.GetStream();
                    s2.ReadTimeout = timeoutMs;
                    s2.WriteTimeout = timeoutMs;
                    using (SslStream ssl = new SslStream(s2, false))
                    {
                        // 显式使用 TLS 1.2 / TLS 1.3，避免 .NET Framework 4.x 默认回退到 TLS 1.0。
                        SslProtocols tlsModern = SslProtocols.Tls12 | (SslProtocols)12288;
                        try
                        {
                            ssl.AuthenticateAsClient(targetHost, null, tlsModern, false);
                        }
                        catch (ArgumentException)
                        {
                            ssl.AuthenticateAsClient(targetHost, null, SslProtocols.Tls12, false);
                        }
                        catch (NotSupportedException)
                        {
                            ssl.AuthenticateAsClient(targetHost, null, SslProtocols.Tls12, false);
                        }
                        // 使用 HTTP/1.0（保留 Host）避免 chunked 编码帧污染正文
                        byte[] httpReq = Encoding.ASCII.GetBytes("GET /cdn-cgi/trace HTTP/1.0\r\nHost: icanhazip.com\r\nUser-Agent: curl/8.0\r\nConnection: close\r\n\r\n");
                        ssl.Write(httpReq, 0, httpReq.Length);
                        using (StreamReader sr = new StreamReader(ssl, Encoding.UTF8))
                        {
                            string all = sr.ReadToEnd();
                            int statusCode;
                            string body;
                            if (TryParseHttpResponseBody(all, out statusCode, out body))
                            {
                                ParseCloudflareTrace(body, out res.EgressIp, out res.EgressCountry);
                            }
                            else if (statusCode > 0)
                            {
                                res.Error = "出口探测 HTTP 状态异常: " + statusCode;
                            }
                            else
                            {
                                res.Error = "出口响应格式无效";
                            }
                        }
                    }
                    if (string.IsNullOrEmpty(res.EgressIp) && string.IsNullOrEmpty(res.Error))
                        res.Error = "出口响应为空";
                }
            }
            catch (Exception ex)
            {
                res.Error = ex.Message;
            }
            return res;
        }

        private static readonly object ServiceCacheLock = new object();
        private static int _cachedServicePid;
        private static DateTime _cachedServiceStartUtc;

        public static void InvalidateServiceCache()
        {
            lock (ServiceCacheLock)
            {
                _cachedServicePid = 0;
                _cachedServiceStartUtc = DateTime.MinValue;
            }
        }

        public static bool IsConfigTimestampStale(DateTime configWriteUtc, DateTime serviceStartUtc)
        {
            return configWriteUtc > serviceStartUtc.AddMilliseconds(500);
        }

        public static bool TryGetServiceProcessId(string serviceName, out int processId)
        {
            processId = 0;
            if (string.IsNullOrEmpty(serviceName)) return false;
            IntPtr scm = NativeMethods.OpenSCManager(null, null, 0x0001 /* SC_MANAGER_CONNECT */);
            if (scm == IntPtr.Zero) return false;
            try
            {
                IntPtr svc = NativeMethods.OpenService(scm, serviceName, 0x0004 /* SERVICE_QUERY_STATUS */);
                if (svc == IntPtr.Zero) return false;
                try
                {
                    NativeMethods.SERVICE_STATUS_PROCESS ssp;
                    int needed;
                    if (!NativeMethods.QueryServiceStatusEx(svc, 0 /* SC_STATUS_PROCESS_INFO */, out ssp,
                        Marshal.SizeOf(typeof(NativeMethods.SERVICE_STATUS_PROCESS)), out needed))
                        return false;
                    if (ssp.dwCurrentState != 4 /* SERVICE_RUNNING */ || ssp.dwProcessId <= 0)
                        return false;
                    processId = ssp.dwProcessId;
                    return true;
                }
                finally
                {
                    NativeMethods.CloseServiceHandle(svc);
                }
            }
            finally
            {
                NativeMethods.CloseServiceHandle(scm);
            }
        }

        public static bool TryGetProcessCreateTimeUtc(int processId, out DateTime createTimeUtc)
        {
            createTimeUtc = DateTime.MinValue;
            if (processId <= 0) return false;
            return GetProcessCreateTimesUtc().TryGetValue(processId, out createTimeUtc);
        }

        // 一次取完整个快照的创建时间，避免每个 PID 都枚举一遍系统进程。
        internal static Dictionary<int, DateTime> GetProcessCreateTimesUtc()
        {
            var times = new Dictionary<int, DateTime>();
            int size = 512 * 1024;
            IntPtr buf = IntPtr.Zero;
            try
            {
                buf = Marshal.AllocHGlobal(size);
                int needed;
                int status = NativeMethods.NtQuerySystemInformation(5 /* SystemProcessInformation */, buf, size, out needed);
                int guard = 0;
                while (status == unchecked((int)0xC0000004) && guard++ < 4)
                {
                    Marshal.FreeHGlobal(buf);
                    buf = IntPtr.Zero;
                    size = Math.Max(size * 2, Math.Max(size, needed) + 65536);
                    buf = Marshal.AllocHGlobal(size);
                    status = NativeMethods.NtQuerySystemInformation(5, buf, size, out needed);
                }
                if (status != 0) return times;

                int headSize = Marshal.SizeOf(typeof(NativeMethods.SYSTEM_PROCESS_INFORMATION_HEAD));
                int validBytes = (needed > 0 && needed <= size) ? needed : size;
                long offset = 0;
                long baseAddr = buf.ToInt64();
                while (offset >= 0 && offset <= validBytes - headSize)
                {
                    IntPtr cur = new IntPtr(baseAddr + offset);
                    NativeMethods.SYSTEM_PROCESS_INFORMATION_HEAD head =
                        (NativeMethods.SYSTEM_PROCESS_INFORMATION_HEAD)Marshal.PtrToStructure(
                            cur, typeof(NativeMethods.SYSTEM_PROCESS_INFORMATION_HEAD));
                    if (head.CreateTime > 0)
                        times[head.UniqueProcessId.ToInt32()] = DateTime.FromFileTimeUtc(head.CreateTime);
                    if (head.NextEntryOffset == 0 || head.NextEntryOffset < (uint)headSize ||
                        offset + head.NextEntryOffset > validBytes)
                        break;
                    offset += head.NextEntryOffset;
                }
            }
            catch { }
            finally
            {
                if (buf != IntPtr.Zero) Marshal.FreeHGlobal(buf);
            }
            return times;
        }

        // 按服务 PID 与单调时间性质缓存启动时刻；若发现文件时间戳晚于缓存启动时刻，
        // 强制重查一次内核进程创建时间以防 Windows 快速复用旧 PID 造成永久误报。
        public static bool IsServiceConfigStaleForPid(
            int pid,
            DateTime configWriteUtc,
            Func<int, DateTime> queryProcessStartUtc)
        {
            if (pid <= 0 || queryProcessStartUtc == null) return false;
            DateTime cachedStart;
            bool hit;
            lock (ServiceCacheLock)
            {
                hit = (pid == _cachedServicePid && _cachedServiceStartUtc != DateTime.MinValue);
                cachedStart = _cachedServiceStartUtc;
            }
            if (hit && !IsConfigTimestampStale(configWriteUtc, cachedStart))
                return false;

            DateTime freshStart = queryProcessStartUtc(pid);
            if (freshStart == DateTime.MinValue) return false;
            lock (ServiceCacheLock)
            {
                _cachedServicePid = pid;
                _cachedServiceStartUtc = freshStart;
            }
            return IsConfigTimestampStale(configWriteUtc, freshStart);
        }

        public static bool IsRunningServiceConfigStale(string configPath)
        {
            try
            {
                if (string.IsNullOrEmpty(configPath) || !File.Exists(configPath)) return false;
                int pid;
                if (!TryGetServiceProcessId(Program.ServiceName, out pid))
                {
                    InvalidateServiceCache();
                    return false;
                }
                DateTime writeUtc = File.GetLastWriteTimeUtc(configPath);
                return IsServiceConfigStaleForPid(pid, writeUtc, delegate (int p)
                {
                    DateTime dt;
                    return TryGetProcessCreateTimeUtc(p, out dt) ? dt : DateTime.MinValue;
                });
            }
            catch
            {
                return false;
            }
        }

        public static int CountActiveSessionLaunchers()
        {
            int count = 0;
            int mySession;
            try { mySession = Process.GetCurrentProcess().SessionId; }
            catch { return 0; }
            Process[] procs;
            try { procs = Process.GetProcesses(); }
            catch { return 0; }
            foreach (Process p in procs)
            {
                try
                {
                    string name = p.ProcessName;
                    bool isLauncher = string.Equals(name, "xq-tun-run", StringComparison.OrdinalIgnoreCase)
                        || name.StartsWith("xq-tun-run-", StringComparison.OrdinalIgnoreCase);
                    if (isLauncher && p.SessionId == mySession) count++;
                }
                catch { }
                finally { p.Dispose(); }
            }
            return count;
        }

        // includeChildren 依赖这个 ETW 会话，会话不存在时新的 [TUN] 子进程会直连。
        public const string TrackingSessionName = "ProxiFyreProcessTree";

        // 普通权限即可查询：4201（ERROR_WMI_INSTANCE_NOT_FOUND）为会话不存在，5（无权查看）也说明会话存在。
        public static bool IsTraceSessionMissing(string name)
        {
            const int nameBytes = 2048;
            int headerSize = Marshal.SizeOf(typeof(NativeMethods.EVENT_TRACE_PROPERTIES));
            int size = headerSize + 2 * nameBytes;
            IntPtr buffer = Marshal.AllocHGlobal(size);
            try
            {
                Marshal.Copy(new byte[size], 0, buffer, size);
                var properties = new NativeMethods.EVENT_TRACE_PROPERTIES();
                properties.BufferSize = (uint)size;
                properties.Settings = new uint[14];
                properties.LoggerNameOffset = (uint)headerSize;
                properties.LogFileNameOffset = (uint)(headerSize + nameBytes);
                Marshal.StructureToPtr(properties, buffer, false);
                return NativeMethods.ControlTrace(0, name, buffer, 0) == 4201;
            }
            finally { Marshal.FreeHGlobal(buffer); }
        }

        // 服务启动后约 1 秒才建立会话，连续 3 次轮询都查不到才算中断。返回 true 时弹一次告警。
        public static bool EvaluateTrackingState(bool missing, ref int missingPolls, ref bool lost)
        {
            missingPolls = missing ? Math.Min(missingPolls + 1, 3) : 0;
            bool alert = missingPolls == 3 && !lost;
            lost = missingPolls == 3;
            return alert;
        }

        // 仅在服务从非运行恢复为运行状态时清除“预期停服”标记；服务仍未停下时绝不提前清零（避免 xq_wintun off 弹 UAC 期间误报崩溃）。
        public static bool ShouldClearExpectedStop(bool wasRunning, bool nowRunning)
        {
            return !wasRunning && nowRunning;
        }

        public static bool EvaluateUnexpectedStopState(
            bool wasRunning,
            bool nowRunningOrStarting,
            bool expectedStop,
            int activeLaunchers,
            int consecutiveStoppedPolls,
            bool currentlyLatched,
            out bool nextLatched,
            out bool triggerAlert)
        {
            nextLatched = false;
            triggerAlert = false;
            if (nowRunningOrStarting || expectedStop || activeLaunchers <= 0)
                return false;
            if (currentlyLatched)
            {
                nextLatched = true;
                return true;
            }
            if (!wasRunning)
                return false;
            if (consecutiveStoppedPolls >= 2)
            {
                nextLatched = true;
                triggerAlert = true;
            }
            return true;
        }

        internal static string BuildStartServiceScript(bool restart)
        {
            return @"
$ErrorActionPreference = 'Stop'
try {
    " + (restart ? "Restart-Service -Name 'ProxiFyreService' -Force" : "Start-Service -Name 'ProxiFyreService'") + @"
    $svc = Get-Service -Name 'ProxiFyreService'
    $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
    Start-Sleep -Milliseconds 400
    $svc.Refresh()
    if ($svc.Status -ne 'Running') { exit 20 }
} catch { exit " + (restart ? "22" : "21") + @" }
exit 0
";
        }

        internal const string StopServiceScript = @"
$ErrorActionPreference = 'Stop'
try {
    Stop-Service -Name 'ProxiFyreService' -Force
    $svc = Get-Service -Name 'ProxiFyreService'
    $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(10))
} catch { exit 23 }
exit 0
";

        public static bool StartServiceElevated(Action onSlow, out string error)
        {
            return RunElevatedPowerShell(BuildStartServiceScript(false), onSlow, out error);
        }

        public static bool RestartServiceElevated(Action onSlow, out string error)
        {
            return RunElevatedPowerShell(BuildStartServiceScript(true), onSlow, out error);
        }

        public static bool StopServiceElevated(Action onSlow, out string error)
        {
            return RunElevatedPowerShell(StopServiceScript, onSlow, out error);
        }

        public static string ComputeSha256Hex(byte[] data)
        {
            if (data == null) data = new byte[0];
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(data);
                StringBuilder sb = new StringBuilder(hash.Length * 2);
                for (int i = 0; i < hash.Length; i++)
                    sb.Append(hash[i].ToString("X2"));
                return sb.ToString();
            }
        }

        public static string ComputeFileSha256Hex(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || !File.Exists(path))
                return "MISSING";
            return ComputeSha256Hex(File.ReadAllBytes(path));
        }

        public static string EncodePowerShellCommand(string script)
        {
            return Convert.ToBase64String(Encoding.Unicode.GetBytes(script ?? string.Empty));
        }

        private static string EscapePsSingleQuoted(string value)
        {
            // PowerShell 将 ASCII 单引号和 Unicode 弯单引号 (U+2018-U+201B) 均视作单引号定界符，必须全部双写转义。
            return Regex.Replace(value ?? string.Empty, "['\u2018\u2019\u201A\u201B]", "$0$0");
        }

        internal static string BuildElevatedConfigWriteScript(
            string stagedPath, string destPath, string expectedOrigHash, string expectedStagedHash, bool restartOnlyIfRunning)
        {
            return string.Format(@"
$ErrorActionPreference = 'Stop'
$StagedPath = '{0}'
$DestPath = '{1}'
$ExpectedOrigHash = '{2}'
$ExpectedStagedHash = '{3}'
$SyncOnly = {4}
", EscapePsSingleQuoted(stagedPath), EscapePsSingleQuoted(destPath),
                EscapePsSingleQuoted(expectedOrigHash), EscapePsSingleQuoted(expectedStagedHash),
                restartOnlyIfRunning ? "$true" : "$false") + @"
function Get-Sha256Hex([byte[]]$data) {
    [BitConverter]::ToString([Security.Cryptography.SHA256]::HashData($data)).Replace('-', '')
}
function Restart-AndCheck {
    Restart-Service -Name 'ProxiFyreService' -Force -ErrorAction Stop
    $svc.Refresh()
    $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(15))
    Start-Sleep -Milliseconds 400
    $svc.Refresh()
    if ($svc.Status -ne 'Running') { throw 'ProxiFyreService' }
}
$bytes = [IO.File]::ReadAllBytes($StagedPath)
if ((Get-Sha256Hex $bytes) -ine $ExpectedStagedHash) { exit 10 }

# 与 xq_wintun route sync-pf 共用互斥锁，覆盖原文件校验、写入、重启和可能的回滚。
$mutex = $null
$locked = $false
$temp = $DestPath + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
try {
    try { $mutex = [Threading.Mutex]::new($false, 'Global\XqWinTunConfig_v1') }
    catch [UnauthorizedAccessException], [Threading.WaitHandleCannotBeOpenedException] { exit 11 }
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { exit 11 }
    $existed = [IO.File]::Exists($DestPath)
    $actualOrig = 'MISSING'
    if ($existed) {
        $original = [IO.File]::ReadAllBytes($DestPath)
        $actualOrig = Get-Sha256Hex $original
    }
    if ($actualOrig -ine $ExpectedOrigHash) { exit 12 }
    $svc = Get-Service -Name 'ProxiFyreService' -ErrorAction Stop
    $wasRunning = $svc.Status -eq 'Running'
    if (!$wasRunning -and $svc.Status -ne 'Stopped') { exit 13 }

    # 已有历史备份时，等重载成功后再替换它。回滚失败则保留 .rollback 供恢复。
    $backup = $DestPath + '.bak'
    $deferBackup = $existed -and [IO.File]::Exists($backup)
    $previous = if ($deferBackup) { $temp + '.rollback' } else { $backup }
    [IO.File]::WriteAllBytes($temp, $bytes)
    if ($existed) {
        [IO.File]::Replace($temp, $DestPath, $previous)
    } else {
        [IO.File]::Move($temp, $DestPath)
    }
    try {
        if (!$SyncOnly -or $wasRunning) { Restart-AndCheck }
        if ($deferBackup) { [IO.File]::Replace($previous, $backup, [NullString]::Value) }
    } catch {
        try {
            if ((Get-Sha256Hex ([IO.File]::ReadAllBytes($DestPath))) -ine $ExpectedStagedHash) { exit 14 }
            if ($deferBackup) {
                [IO.File]::Replace($previous, $DestPath, [NullString]::Value)
            } elseif ($existed) {
                [IO.File]::WriteAllBytes($temp, $original)
                [IO.File]::Replace($temp, $DestPath, [NullString]::Value)
            } else {
                [IO.File]::Delete($DestPath)
            }
        } catch { exit 15 }
        try {
            if ($wasRunning) {
                Restart-AndCheck
            } elseif (!$SyncOnly) {
                # 重载报错时服务可能已经启动，回滚后须恢复原来的停止状态。
                $svc.Refresh()
                if ($svc.Status -notin 'Stopped', 'StopPending') {
                    Stop-Service -Name 'ProxiFyreService' -Force -NoWait -ErrorAction Stop
                }
                $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(15))
            }
        } catch { exit 16 }
        exit 17
    }
} catch { exit 18 }
finally {
    try { [IO.File]::Delete($temp) } catch { }
    if ($locked) { $mutex.ReleaseMutex() }
    if ($mutex) { $mutex.Dispose() }
}
exit 0
";
        }

        public static bool SaveAndSyncRoutesElevated(string newJsonContent, string expectedOrigHash, Action onSlow, out string error)
        {
            return RunConfigWriteElevated(newJsonContent, expectedOrigHash, onSlow, restartOnlyIfRunning: true, error: out error);
        }

        public static bool SaveAndReloadElevated(string newJsonContent, string expectedOrigHash, Action onSlow, out string error)
        {
            return RunConfigWriteElevated(newJsonContent, expectedOrigHash, onSlow, restartOnlyIfRunning: false, error: out error);
        }

        private static bool RunConfigWriteElevated(string newJsonContent, string expectedOrigHash, Action onSlow, bool restartOnlyIfRunning, out string error)
        {
            string stagedPath = null;
            try
            {
                string tempDir = Path.Combine(Path.GetTempPath(), "xq-wintun-ui");
                Directory.CreateDirectory(tempDir);
                stagedPath = Path.Combine(tempDir, "app-config." + Guid.NewGuid().ToString("N") + ".json");
                byte[] payloadBytes = Encoding.UTF8.GetBytes(newJsonContent);
                File.WriteAllBytes(stagedPath, payloadBytes);
                string script = BuildElevatedConfigWriteScript(stagedPath, Program.ConfigPath, expectedOrigHash,
                    ComputeSha256Hex(payloadBytes), restartOnlyIfRunning);
                return RunElevatedPowerShell(script, onSlow, out error);
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
            finally
            {
                try { if (stagedPath != null) File.Delete(stagedPath); } catch { }
            }
        }

        // 通过退出码回传错误，提权进程无需向用户临时目录写入日志。
        internal static string ElevatedError(int code)
        {
            switch (code)
            {
                case 10: return "临时配置载荷 SHA-256 校验失败，已拒绝写入。";
                case 11: return "配置锁已被占用或无法打开，请稍后重试。";
                case 12: return "磁盘 app-config.json 已被其他程序修改，已阻止覆盖，请先重新读取。";
                case 13: return "服务正在切换状态，未写入配置，请稍后重试。";
                case 14: return "保存失败，磁盘配置已再次变化，已停止回滚。请检查配置、服务及 .rollback 或 .bak 备份。";
                case 15: return "保存失败且配置回滚失败，请检查 app-config.json 及 .rollback 或 .bak 备份。";
                case 16: return "配置已回滚，但服务恢复失败。请检查服务状态和事件日志。";
                case 17: return "服务重载或备份更新失败，配置已回滚。请检查配置和备份文件后重试。";
                case 18: return "读取服务状态、备份或写入配置失败，请检查权限和文件占用。";
                case 20: return "ProxiFyreService 启动后随即停止，请检查配置和事件日志。";
                case 21: return "ProxiFyreService 未能按时启动，请检查服务状态和事件日志。";
                case 22: return "ProxiFyreService 未能按时重启，请检查配置和事件日志。";
                case 23: return "ProxiFyreService 未能按时停止，请检查服务状态和事件日志。";
                default: return "提权操作失败（退出码 " + code + "），请检查服务状态和事件日志。";
            }
        }

        internal static bool WaitForElevatedProcess(Process process, int notifyAfterMs, Action onSlow, out string error)
        {
            if (!process.WaitForExit(notifyAfterMs))
            {
                // 提醒不等于完成，进程退出前仍需保留暂存文件、操作锁及停服监测状态。
                try { onSlow(); }
                catch (Exception) { }
                process.WaitForExit();
            }
            error = process.ExitCode == 0 ? null : ElevatedError(process.ExitCode);
            return error == null;
        }

        internal static readonly string ElevatedPwshPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"PowerShell\7\pwsh.exe");

        private static bool RunElevatedPowerShell(string commandBody, Action onSlow, out string error)
        {
            if (!File.Exists(ElevatedPwshPath))
            {
                error = "托盘管理员操作仅支持标准安装目录下的 PowerShell 7，未找到 " + ElevatedPwshPath;
                return false;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = ElevatedPwshPath;
                psi.Verb = "runas";
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                psi.UseShellExecute = true;
                psi.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + EncodePowerShellCommand(commandBody);
                using (Process p = Process.Start(psi))
                {
                    if (p == null) { error = "无法启动提权进程"; return false; }
                    return WaitForElevatedProcess(p, 60000, onSlow, out error);
                }
            }
            catch (System.ComponentModel.Win32Exception wex)
            {
                error = wex.NativeErrorCode == 1223 ? null : wex.Message;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
        }
    }

    internal sealed class RouteEntry
    {
        public string Name;
        public int Port;
        public string Mode;
        public string Group;
        public string Region;
    }

    internal sealed class RoutesConfig
    {
        public string DefaultRoute = "";
        public string ControllerMode = "auto";
        public string ClashVergeDataDir = "";
        public string HttpUrl = "";
        public string Secret = "";
        public List<RouteEntry> Routes = new List<RouteEntry>();
    }

    internal sealed class MihomoControllerInfo
    {
        public bool IsPipe;
        public string PipeName;
        public string BaseUrl;
        public string Secret;
        public string Source;
    }

    internal sealed class MihomoProxyInfo
    {
        public string Name;
        public string Type;
        public string Now;
        public int LastDelay;
        public List<string> All = new List<string>();
    }

    internal static class MihomoApiClient
    {
        private static readonly Regex RouteNameRegex = new Regex(@"\A[A-Za-z0-9][A-Za-z0-9._-]{0,31}\z");

        public static bool IsValidRouteName(string name)
        {
            return !string.IsNullOrWhiteSpace(name) && RouteNameRegex.IsMatch(name);
        }

        public static string GetRoutesFilePath()
        {
            string envPath = Environment.GetEnvironmentVariable("XQ_WINTUN_ROUTES_FILE");
            if (!string.IsNullOrWhiteSpace(envPath)) return envPath.Trim();
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(Path.Combine(localApp, "xq-wintun"), "routes.json");
        }

        public static RoutesConfig GetDefaultRoutesConfig()
        {
            RoutesConfig cfg = new RoutesConfig();
            cfg.Routes.Add(new RouteEntry { Name = "us",     Port = 17001, Mode = "mihomo", Group = "美国出口",   Region = "US" });
            cfg.Routes.Add(new RouteEntry { Name = "sg",     Port = 17002, Mode = "mihomo", Group = "新加坡出口", Region = "SG" });
            cfg.Routes.Add(new RouteEntry { Name = "jp",     Port = 17003, Mode = "mihomo", Group = "日本出口",   Region = "JP" });
            cfg.Routes.Add(new RouteEntry { Name = "hk",     Port = 17004, Mode = "mihomo", Group = "香港出口",   Region = "HK" });
            cfg.Routes.Add(new RouteEntry { Name = "de",     Port = 17005, Mode = "mihomo", Group = "德国出口",   Region = "DE" });
            cfg.Routes.Add(new RouteEntry { Name = "uk",     Port = 17006, Mode = "mihomo", Group = "英国出口",   Region = "UK" });
            cfg.Routes.Add(new RouteEntry { Name = "kr",     Port = 17007, Mode = "mihomo", Group = "韩国出口",   Region = "KR" });
            cfg.Routes.Add(new RouteEntry { Name = "v2rayn", Port = 16880, Mode = "direct", Group = "",           Region = "" });
            return cfg;
        }

        public static RoutesConfig LoadRoutesConfig()
        {
            return LoadRoutesConfig(GetRoutesFilePath());
        }

        public static RoutesConfig LoadRoutesConfig(string path)
        {
            RoutesConfig cfg;
            string err;
            if (TryLoadRoutesConfig(path, out cfg, out err))
                return cfg;
            return GetDefaultRoutesConfig();
        }

        public static bool TryLoadRoutesConfig(string path, out RoutesConfig cfg, out string error)
        {
            error = null;
            if (string.IsNullOrWhiteSpace(path) || !File.Exists(path))
            {
                cfg = GetDefaultRoutesConfig();
                return true;
            }
            try
            {
                string raw = File.ReadAllText(path, Encoding.UTF8);
                if (string.IsNullOrWhiteSpace(raw))
                {
                    cfg = GetDefaultRoutesConfig();
                    return true;
                }
                object parsedObj = new JavaScriptSerializer().DeserializeObject(raw);
                Dictionary<string, object> root = parsedObj as Dictionary<string, object>;
                if (root == null)
                {
                    cfg = null;
                    error = "顶层 JSON 必须为对象";
                    return false;
                }

                RoutesConfig res = new RoutesConfig();
                if (root.ContainsKey("defaultRoute") && root["defaultRoute"] is string)
                {
                    string dr = ((string)root["defaultRoute"]).Trim();
                    if (IsValidRouteName(dr)) res.DefaultRoute = dr;
                }
                Dictionary<string, object> ctrl = root.ContainsKey("controller") ? root["controller"] as Dictionary<string, object> : null;
                if (ctrl != null)
                {
                    if (ctrl.ContainsKey("mode") && ctrl["mode"] is string) res.ControllerMode = (string)ctrl["mode"];
                    if (ctrl.ContainsKey("clashVergeDataDir") && ctrl["clashVergeDataDir"] is string) res.ClashVergeDataDir = (string)ctrl["clashVergeDataDir"];
                    if (ctrl.ContainsKey("httpUrl") && ctrl["httpUrl"] is string) res.HttpUrl = (string)ctrl["httpUrl"];
                    if (ctrl.ContainsKey("secret") && ctrl["secret"] is string) res.Secret = (string)ctrl["secret"];
                }

                if (ctrl != null && root.Count == 1 + (root.ContainsKey("version") ? 1 : 0) + (root.ContainsKey("defaultRoute") ? 1 : 0))
                {
                    res.Routes.AddRange(GetDefaultRoutesConfig().Routes);
                    cfg = res;
                    return true;
                }
                object routesRaw = root.ContainsKey("routes") ? root["routes"] : null;
                object[] arr = routesRaw as object[];
                if (arr == null || arr.Length == 0)
                {
                    cfg = null;
                    error = "缺少非空 routes 数组";
                    return false;
                }

                HashSet<string> seenNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                HashSet<int> seenPorts = new HashSet<int>();
                for (int i = 0; i < arr.Length; i++)
                {
                    Dictionary<string, object> r = arr[i] as Dictionary<string, object>;
                    if (r == null)
                    {
                        cfg = null;
                        error = "routes[" + i + "] 不是有效对象";
                        return false;
                    }
                    string name = r.ContainsKey("name") ? (r["name"] as string) : null;
                    string trimmedName = name != null ? name.Trim() : "";
                    if (!IsValidRouteName(trimmedName))
                    {
                        cfg = null;
                        error = "routes[" + i + "].name 无效";
                        return false;
                    }
                    int port = 0;
                    if (!r.ContainsKey("port") || !int.TryParse(Convert.ToString(r["port"], CultureInfo.InvariantCulture), out port) || port < 1 || port > 65535)
                    {
                        cfg = null;
                        error = "routes[" + i + "].port 无效";
                        return false;
                    }
                    if (!seenNames.Add(trimmedName))
                    {
                        cfg = null;
                        error = "存在重复路由别名: " + trimmedName;
                        return false;
                    }
                    if (!seenPorts.Add(port))
                    {
                        cfg = null;
                        error = "存在重复路由端口: " + port;
                        return false;
                    }
                    string mode = r.ContainsKey("mode") && string.Equals(r["mode"] as string, "direct", StringComparison.OrdinalIgnoreCase) ? "direct" : "mihomo";
                    string grp = (mode == "mihomo" && r.ContainsKey("group") && r["group"] is string) ? ((string)r["group"]).Trim() : "";
                    string reg = "";
                    if (r.ContainsKey("region") && r["region"] is string)
                    {
                        string up = ((string)r["region"]).Trim().ToUpperInvariant();
                        if (Program.IsSupportedRegion(up)) reg = up;
                    }
                    res.Routes.Add(new RouteEntry { Name = trimmedName, Port = port, Mode = mode, Group = grp, Region = reg });
                }
                cfg = res;
                return true;
            }
            catch (Exception ex)
            {
                cfg = null;
                error = ex.Message;
                return false;
            }
        }

        public static void SaveRoutesConfig(RoutesConfig cfg)
        {
            SaveRoutesConfig(cfg, GetRoutesFilePath());
        }

        public static void SaveRoutesConfig(RoutesConfig cfg, string path)
        {
            string dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            Dictionary<string, object> doc = new Dictionary<string, object>();
            doc["version"] = 1;
            doc["defaultRoute"] = cfg.DefaultRoute ?? "";
            Dictionary<string, object> ctrl = new Dictionary<string, object>();
            ctrl["mode"] = string.IsNullOrWhiteSpace(cfg.ControllerMode) ? "auto" : cfg.ControllerMode;
            ctrl["clashVergeDataDir"] = cfg.ClashVergeDataDir ?? "";
            ctrl["httpUrl"] = cfg.HttpUrl ?? "";
            ctrl["secret"] = cfg.Secret ?? "";
            doc["controller"] = ctrl;

            ArrayList list = new ArrayList();
            foreach (RouteEntry r in cfg.Routes)
            {
                Dictionary<string, object> item = new Dictionary<string, object>();
                item["name"] = r.Name;
                item["port"] = r.Port;
                item["mode"] = r.Mode;
                item["group"] = string.IsNullOrWhiteSpace(r.Group) ? null : r.Group;
                item["region"] = string.IsNullOrWhiteSpace(r.Region) ? null : r.Region.ToUpperInvariant();
                list.Add(item);
            }
            doc["routes"] = list;

            string json = ConfigHelper.FormatJsonIndented(doc);
            string tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                File.WriteAllText(tmp, json, new UTF8Encoding(false));
                if (File.Exists(path))
                    File.Replace(tmp, path, null);
                else
                    File.Move(tmp, path);
            }
            finally
            {
                try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
            }
        }

        public static string ParseYamlScalar(string raw)
        {
            if (raw == null) return "";
            string s = raw.Trim();
            if (s.Length == 0) return "";
            if (s[0] == '"')
            {
                StringBuilder sb = new StringBuilder();
                for (int i = 1; i < s.Length; i++)
                {
                    char c = s[i];
                    if (c == '\\' && i + 1 < s.Length)
                    {
                        i++;
                        char nx = s[i];
                        if (nx == 'n') sb.Append('\n');
                        else if (nx == 'r') sb.Append('\r');
                        else if (nx == 't') sb.Append('\t');
                        else sb.Append(nx);
                    }
                    else if (c == '"') break;
                    else sb.Append(c);
                }
                return sb.ToString();
            }
            if (s[0] == '\'')
            {
                StringBuilder sb = new StringBuilder();
                for (int i = 1; i < s.Length; i++)
                {
                    char c = s[i];
                    if (c == '\'' && i + 1 < s.Length && s[i + 1] == '\'') { sb.Append('\''); i++; }
                    else if (c == '\'') break;
                    else sb.Append(c);
                }
                return sb.ToString();
            }
            int commentIdx = s.IndexOf(" #", StringComparison.Ordinal);
            if (commentIdx >= 0) s = s.Substring(0, commentIdx).TrimEnd();
            else if (s[0] == '#') return "";
            if (string.Equals(s, "null", StringComparison.OrdinalIgnoreCase) || s == "~") return "";
            return s;
        }

        public static string NormalizeHttpControllerUrl(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return "";
            string v = raw.Trim().TrimEnd('/');
            if (v.StartsWith(":", StringComparison.Ordinal)) v = "127.0.0.1" + v;
            else if (Regex.IsMatch(v, @"^0\.0\.0\.0:\d+$")) v = "127.0.0.1" + v.Substring(7);
            else if (Regex.IsMatch(v, @"^https?://0\.0\.0\.0:\d+$", RegexOptions.IgnoreCase))
                v = Regex.Replace(v, @"^(https?://)0\.0\.0\.0(:)", "${1}127.0.0.1$2", RegexOptions.IgnoreCase);
            if (!v.StartsWith("http://", StringComparison.OrdinalIgnoreCase) && !v.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
                v = "http://" + v;
            return v;
        }

        public static MihomoControllerInfo ResolveController(RoutesConfig cfg)
        {
            string envEp = Environment.GetEnvironmentVariable("XQ_WINTUN_MIHOMO_ENDPOINT");
            if (!string.IsNullOrWhiteSpace(envEp))
            {
                string ep = envEp.Trim();
                string sec = Environment.GetEnvironmentVariable("XQ_WINTUN_MIHOMO_SECRET") ?? "";
                if (ep.StartsWith("pipe://", StringComparison.OrdinalIgnoreCase))
                    return new MihomoControllerInfo { IsPipe = true, PipeName = ep.Substring(7), Secret = sec, Source = "env" };
                if (ep.StartsWith(@"\\.\pipe\", StringComparison.OrdinalIgnoreCase))
                    return new MihomoControllerInfo { IsPipe = true, PipeName = ep.Substring(9), Secret = sec, Source = "env" };
                return new MihomoControllerInfo { IsPipe = false, BaseUrl = NormalizeHttpControllerUrl(ep), Secret = sec, Source = "env" };
            }

            if (cfg != null && !string.IsNullOrWhiteSpace(cfg.HttpUrl))
            {
                return new MihomoControllerInfo { IsPipe = false, BaseUrl = NormalizeHttpControllerUrl(cfg.HttpUrl), Secret = cfg.Secret ?? "", Source = "routes.json" };
            }

            string cvDir = (cfg != null && !string.IsNullOrWhiteSpace(cfg.ClashVergeDataDir))
                ? cfg.ClashVergeDataDir.Trim()
                : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "io.github.clash-verge-rev.clash-verge-rev");
            string cvYaml = Path.Combine(cvDir, "clash-verge.yaml");
            if (File.Exists(cvYaml))
            {
                try
                {
                    string text = File.ReadAllText(cvYaml, Encoding.UTF8);
                    // 仅匹配水平空白 [ \t]*，避免空值键跨行吞噬下一行。
                    Match pm = Regex.Match(text, @"(?m)^external-controller-pipe:[ \t]*([^\r\n]*)");
                    Match hm = Regex.Match(text, @"(?m)^external-controller:[ \t]*([^\r\n]*)");
                    Match sm = Regex.Match(text, @"(?m)^secret:[ \t]*([^\r\n]*)");
                    string pipeVal = pm.Success ? ParseYamlScalar(pm.Groups[1].Value) : "";
                    string httpVal = hm.Success ? ParseYamlScalar(hm.Groups[1].Value) : "";
                    string secretVal = sm.Success ? ParseYamlScalar(sm.Groups[1].Value) : "";
                    if (pipeVal.StartsWith(@"\\.\pipe\", StringComparison.OrdinalIgnoreCase))
                        return new MihomoControllerInfo { IsPipe = true, PipeName = pipeVal.Substring(9), Secret = secretVal, Source = "Clash Verge Pipe" };
                    if (!string.IsNullOrEmpty(httpVal))
                        return new MihomoControllerInfo { IsPipe = false, BaseUrl = NormalizeHttpControllerUrl(httpVal), Secret = secretVal, Source = "Clash Verge HTTP" };
                }
                catch { }
            }
            return null;
        }

        internal static bool SendRequest(MihomoControllerInfo ctrl, string method, string relPath, string bodyJson, int timeoutMs, out string responseBody, out string error)
        {
            responseBody = null;
            error = null;
            if (ctrl == null)
            {
                error = "未发现 Clash Verge Rev / Mihomo 控制接口";
                return false;
            }
            if (!relPath.StartsWith("/", StringComparison.Ordinal)) relPath = "/" + relPath;
            byte[] bodyBytes = string.IsNullOrEmpty(bodyJson) ? new byte[0] : Encoding.UTF8.GetBytes(bodyJson);

            if (ctrl.IsPipe)
            {
                return SendPipeRequest(ctrl, method, relPath, bodyBytes, timeoutMs, out responseBody, out error);
            }
            return SendHttpRequest(ctrl, method, relPath, bodyBytes, timeoutMs, out responseBody, out error);
        }

        private static bool SendPipeRequest(MihomoControllerInfo ctrl, string method, string relPath, byte[] bodyBytes, int timeoutMs, out string responseBody, out string error)
        {
            responseBody = null;
            error = null;
            CancellationTokenSource cts = null;
            try
            {
                cts = new CancellationTokenSource(timeoutMs);
                using (NamedPipeClientStream pipe = new NamedPipeClientStream(".", ctrl.PipeName, PipeDirection.InOut, PipeOptions.Asynchronous))
                {
                    pipe.Connect(timeoutMs);
                    // .NET Framework 4.x 的 NamedPipeClientStream.ReadAsync/WriteAsync 不响应 CancellationToken，
                    // 必须在超时回调中显式调用 CancelIoEx + Close 中止底层重叠 I/O，防止后台线程永久卡死。
                    using (cts.Token.Register(delegate
                    {
                        try
                        {
                            SafeHandle h = pipe.SafePipeHandle;
                            if (h != null && !h.IsClosed && !h.IsInvalid)
                                NativeMethods.CancelIoEx(h, IntPtr.Zero);
                        }
                        catch { }
                        try { pipe.Close(); } catch { }
                    }))
                    {
                        StringBuilder sb = new StringBuilder();
                        sb.Append(method).Append(' ').Append(relPath).Append(" HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n");
                        if (!string.IsNullOrEmpty(ctrl.Secret))
                            sb.Append("Authorization: Bearer ").Append(ctrl.Secret).Append("\r\n");
                        if (bodyBytes.Length > 0)
                            sb.Append("Content-Type: application/json; charset=utf-8\r\nContent-Length: ").Append(bodyBytes.Length).Append("\r\n");
                        sb.Append("\r\n");
                        byte[] header = Encoding.ASCII.GetBytes(sb.ToString());
                        pipe.WriteAsync(header, 0, header.Length, cts.Token).GetAwaiter().GetResult();
                        if (bodyBytes.Length > 0)
                            pipe.WriteAsync(bodyBytes, 0, bodyBytes.Length, cts.Token).GetAwaiter().GetResult();
                        pipe.FlushAsync(cts.Token).GetAwaiter().GetResult();

                        using (MemoryStream ms = new MemoryStream())
                        {
                            byte[] buf = new byte[8192];
                            while (true)
                            {
                                int n = pipe.ReadAsync(buf, 0, buf.Length, cts.Token).GetAwaiter().GetResult();
                                if (n <= 0) break;
                                ms.Write(buf, 0, n);
                            }
                            byte[] raw = ms.ToArray();
                            if (raw.Length == 0)
                            {
                                error = "Mihomo IPC 返回空响应";
                                return false;
                            }
                            int sep = -1;
                            for (int i = 0; i <= raw.Length - 4; i++)
                            {
                                if (raw[i] == 13 && raw[i + 1] == 10 && raw[i + 2] == 13 && raw[i + 3] == 10)
                                {
                                    sep = i;
                                    break;
                                }
                            }
                            string headText = sep >= 0 ? Encoding.ASCII.GetString(raw, 0, sep) : Encoding.ASCII.GetString(raw);
                            string firstLine = headText.Split(new[] { "\r\n" }, StringSplitOptions.None)[0];
                            int code = 0;
                            Match cm = Regex.Match(firstLine, @"^HTTP/\d\.\d\s+(\d{3})");
                            if (cm.Success) int.TryParse(cm.Groups[1].Value, out code);
                            string bodyText = (sep >= 0 && sep + 4 < raw.Length) ? Encoding.UTF8.GetString(raw, sep + 4, raw.Length - sep - 4) : "";
                            if (code < 200 || code >= 300)
                            {
                                error = "HTTP " + code + ": " + bodyText.Trim();
                                return false;
                            }
                            responseBody = bodyText;
                            return true;
                        }
                    }
                }
            }
            catch (OperationCanceledException)
            {
                error = "Mihomo IPC 请求超时 (" + timeoutMs + "ms)";
                return false;
            }
            catch (System.TimeoutException)
            {
                error = "Mihomo IPC 连接超时 (" + timeoutMs + "ms)";
                return false;
            }
            catch (Exception ex)
            {
                if (cts != null && cts.IsCancellationRequested)
                {
                    error = "Mihomo IPC 请求超时 (" + timeoutMs + "ms)";
                    return false;
                }
                error = ex.Message;
                return false;
            }
            finally
            {
                if (cts != null) cts.Dispose();
            }
        }

        private static bool SendHttpRequest(MihomoControllerInfo ctrl, string method, string relPath, byte[] bodyBytes, int timeoutMs, out string responseBody, out string error)
        {
            responseBody = null;
            error = null;
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(ctrl.BaseUrl + relPath);
                req.Method = method;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.Proxy = null; // 显式绕过任何系统或环境变量代理
                if (!string.IsNullOrEmpty(ctrl.Secret))
                    req.Headers["Authorization"] = "Bearer " + ctrl.Secret;
                if (bodyBytes.Length > 0)
                {
                    req.ContentType = "application/json; charset=utf-8";
                    req.ContentLength = bodyBytes.Length;
                    using (Stream rs = req.GetRequestStream())
                        rs.Write(bodyBytes, 0, bodyBytes.Length);
                }
                else if (method == "PUT" || method == "POST")
                {
                    req.ContentLength = 0;
                }
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (Stream s = resp.GetResponseStream())
                using (StreamReader sr = s != null ? new StreamReader(s, Encoding.UTF8) : null)
                {
                    responseBody = sr != null ? sr.ReadToEnd() : "";
                    return true;
                }
            }
            catch (WebException wex)
            {
                string detail = wex.Message;
                try
                {
                    using (WebResponse errResp = wex.Response)
                    {
                        if (errResp != null)
                        {
                            using (Stream s = errResp.GetResponseStream())
                            using (StreamReader sr = s != null ? new StreamReader(s, Encoding.UTF8) : null)
                            {
                                string b = sr != null ? sr.ReadToEnd().Trim() : "";
                                if (!string.IsNullOrEmpty(b)) detail = b;
                            }
                        }
                    }
                }
                catch { }
                error = detail;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
        }

        public static bool GetProxiesSnapshot(MihomoControllerInfo ctrl, out Dictionary<string, MihomoProxyInfo> result, out string error)
        {
            result = new Dictionary<string, MihomoProxyInfo>(StringComparer.OrdinalIgnoreCase);
            string body;
            if (!SendRequest(ctrl, "GET", "/proxies", null, 3000, out body, out error))
                return false;
            try
            {
                Dictionary<string, object> root = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(body);
                Dictionary<string, object> proxies = root != null && root.ContainsKey("proxies") ? root["proxies"] as Dictionary<string, object> : null;
                if (proxies == null) return true;
                foreach (KeyValuePair<string, object> kv in proxies)
                {
                    Dictionary<string, object> p = kv.Value as Dictionary<string, object>;
                    if (p == null) continue;
                    MihomoProxyInfo info = new MihomoProxyInfo();
                    info.Name = p.ContainsKey("name") && p["name"] is string ? (string)p["name"] : kv.Key;
                    info.Type = p.ContainsKey("type") && p["type"] is string ? (string)p["type"] : "";
                    info.Now = p.ContainsKey("now") && p["now"] is string ? (string)p["now"] : "";
                    ArrayList all = p.ContainsKey("all") ? p["all"] as ArrayList : null;
                    if (all != null)
                    {
                        foreach (object a in all)
                        {
                            string s = a as string;
                            if (!string.IsNullOrEmpty(s)) info.All.Add(s);
                        }
                    }
                    ArrayList hist = p.ContainsKey("history") ? p["history"] as ArrayList : null;
                    if (hist != null && hist.Count > 0)
                    {
                        Dictionary<string, object> last = hist[hist.Count - 1] as Dictionary<string, object>;
                        int d;
                        if (last != null && last.ContainsKey("delay") && int.TryParse(Convert.ToString(last["delay"], CultureInfo.InvariantCulture), out d))
                            info.LastDelay = d;
                    }
                    result[info.Name] = info;
                }
                // Mihomo v1.19+ 中 proxy-providers 节点仅位于 /providers/proxies 下，best-effort 合并以显示订阅节点的类型与历史延迟。
                string provBody, provErr;
                if (SendRequest(ctrl, "GET", "/providers/proxies", null, 3000, out provBody, out provErr) && !string.IsNullOrEmpty(provBody))
                {
                    try
                    {
                        Dictionary<string, object> pRoot = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(provBody);
                        Dictionary<string, object> provs = pRoot != null && pRoot.ContainsKey("providers") ? pRoot["providers"] as Dictionary<string, object> : null;
                        if (provs != null)
                        {
                            foreach (KeyValuePair<string, object> kv in provs)
                            {
                                Dictionary<string, object> pv = kv.Value as Dictionary<string, object>;
                                if (pv == null) continue;
                                string vType = pv.ContainsKey("vehicleType") ? pv["vehicleType"] as string : null;
                                if (string.Equals(vType, "Compatible", StringComparison.OrdinalIgnoreCase)) continue;
                                ArrayList pList = pv.ContainsKey("proxies") ? pv["proxies"] as ArrayList : null;
                                if (pList == null) continue;
                                foreach (object itemObj in pList)
                                {
                                    Dictionary<string, object> p = itemObj as Dictionary<string, object>;
                                    if (p == null) continue;
                                    string pName = p.ContainsKey("name") ? p["name"] as string : null;
                                    if (string.IsNullOrEmpty(pName) || result.ContainsKey(pName)) continue;
                                    MihomoProxyInfo info = new MihomoProxyInfo();
                                    info.Name = pName;
                                    info.Type = p.ContainsKey("type") && p["type"] is string ? (string)p["type"] : "";
                                    ArrayList hist = p.ContainsKey("history") ? p["history"] as ArrayList : null;
                                    if (hist != null && hist.Count > 0)
                                    {
                                        Dictionary<string, object> last = hist[hist.Count - 1] as Dictionary<string, object>;
                                        int d;
                                        if (last != null && last.ContainsKey("delay") && int.TryParse(Convert.ToString(last["delay"], CultureInfo.InvariantCulture), out d))
                                            info.LastDelay = d;
                                    }
                                    result[info.Name] = info;
                                }
                            }
                        }
                    }
                    catch { }
                }
                return true;
            }
            catch (Exception ex)
            {
                error = "解析 /proxies 失败: " + ex.Message;
                return false;
            }
        }

        public static bool SwitchGroupNode(MihomoControllerInfo ctrl, string groupName, string nodeName, out string error)
        {
            Dictionary<string, object> payload = new Dictionary<string, object>();
            payload["name"] = nodeName;
            string bodyJson = new JavaScriptSerializer().Serialize(payload);
            string resp;
            string path = "/proxies/" + Uri.EscapeDataString(groupName);
            return SendRequest(ctrl, "PUT", path, bodyJson, 3000, out resp, out error);
        }

        public static bool MeasureGroupDelays(MihomoControllerInfo ctrl, string groupName, out Dictionary<string, int> delays, out string error)
        {
            delays = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            string testUrl = Uri.EscapeDataString("https://www.gstatic.com/generate_204");
            string path = "/group/" + Uri.EscapeDataString(groupName) + "/delay?url=" + testUrl + "&timeout=5000";
            string resp;
            if (!SendRequest(ctrl, "GET", path, null, 10000, out resp, out error))
                return false;
            try
            {
                Dictionary<string, object> map = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(resp);
                if (map != null)
                {
                    foreach (KeyValuePair<string, object> kv in map)
                    {
                        int d;
                        if (int.TryParse(Convert.ToString(kv.Value, CultureInfo.InvariantCulture), out d))
                            delays[kv.Key] = d;
                    }
                }
                return true;
            }
            catch (Exception ex)
            {
                error = "解析测速结果失败: " + ex.Message;
                return false;
            }
        }

        public static bool RefreshHttpProviders(MihomoControllerInfo ctrl, out int refreshedCount, out string error)
        {
            refreshedCount = 0;
            string resp;
            if (!SendRequest(ctrl, "GET", "/providers/proxies", null, 3000, out resp, out error))
                return false;
            List<string> httpProviders = new List<string>();
            try
            {
                Dictionary<string, object> root = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(resp);
                Dictionary<string, object> provs = root != null && root.ContainsKey("providers") ? root["providers"] as Dictionary<string, object> : null;
                if (provs != null)
                {
                    foreach (KeyValuePair<string, object> kv in provs)
                    {
                        Dictionary<string, object> item = kv.Value as Dictionary<string, object>;
                        if (item != null && item.ContainsKey("vehicleType") && string.Equals(item["vehicleType"] as string, "HTTP", StringComparison.OrdinalIgnoreCase))
                            httpProviders.Add(kv.Key);
                    }
                }
            }
            catch (Exception ex)
            {
                error = "解析订阅提供者失败: " + ex.Message;
                return false;
            }
            foreach (string pn in httpProviders)
            {
                string r2;
                if (!SendRequest(ctrl, "PUT", "/providers/proxies/" + Uri.EscapeDataString(pn), null, 15000, out r2, out error))
                    return false;
                refreshedCount++;
            }
            return true;
        }
    }
}

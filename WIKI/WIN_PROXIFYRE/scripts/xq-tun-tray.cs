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
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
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
        public const string ConfigPath = @"C:\Program Files\ProxiFyre\app-config.json";
        public const string OfficialUiPath = @"C:\Program Files\ProxiFyre\ProxiFyreUI.exe";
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
            string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string fallback = Path.Combine(programFiles, @"PowerShell\7\pwsh.exe");
            return File.Exists(fallback) ? fallback : null;
        }

        // 托盘只拼命令，地区设置与启动前检查都由 xq_wintun shell 完成。
        public static string BuildShellArguments(string scriptPath, string region)
        {
            if (region == null) region = "";
            if (region != "" && region != "US" && region != "SG")
                throw new ArgumentException("Unsupported region: " + region);
            // PowerShell 把 ' ‘ ’ ‚ ‛ 都当作单引号，每个都要加倍转义。
            string quoted = Regex.Replace(scriptPath, "['\u2018\u2019\u201A\u201B]", "$0$0");
            string command = ". '" + quoted + "'; xq_wintun shell";
            if (region != "") command += " -" + region;
            return "-NoLogo -NoProfile -Command \"" + command + "\"";
        }

        // 旧版脚本会静默忽略 -US/-SG，只接受带匹配标记的脚本。
        public const string TrayApiMarker = "# xq_wintun-tray-api: 1";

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

        // 托盘可能是从 [TUN] 会话里启动的，新终端不能继承会话标记和地区变量。
        public static void PrepareShellEnvironment(StringDictionary env)
        {
            env.Remove("XQ_WINTUN_ACTIVE");
            env.Remove("XQ_WINTUN_ROOT_PID");
            if (env.ContainsKey("XQ_WINTUN_REGION"))
            {
                foreach (string name in new[] { "XQ_WINTUN_REGION", "TZ", "LANG", "LC_ALL", "LC_CTYPE" })
                    env.Remove(name);
            }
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
        private long _expectedStopDeadlineTicks;
        private readonly System.Windows.Forms.Timer _pollTimer;
        private readonly ToolStripMenuItem _statusItem;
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

            ToolStripMenuItem shellMenu = new ToolStripMenuItem("打开透明代理终端 (xq_wintun shell)");
            shellMenu.Padding = new Padding(4, 4, 4, 4);
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("默认 (继承当前时区与语言)", null, OnOpenShellDefault));
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("US · 洛杉矶时区 · 英文 (-US)", null, OnOpenShellUS));
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("SG · 新加坡时区 · 中文 (-SG)", null, OnOpenShellSG));
            _menu.Items.Add(shellMenu);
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

            ApplyMenuTheme(_menu);
            _menu.Opening += delegate
            {
                bool svcUp = Program.IsServiceRunning();
                _reloadItem.Text = svcUp ? "刷新重加载配置 (Restart Service)" : "重新启动服务 (Start Service)";
                _stopItem.Text = svcUp ? "关闭 xq_wintun (停止服务)" : "退出托盘";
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

        internal void MarkExpectedStop()
        {
            Interlocked.Exchange(ref _expectedStopDeadlineTicks, DateTime.UtcNow.AddSeconds(20).Ticks);
        }

        private void ClearExpectedStop()
        {
            Interlocked.Exchange(ref _expectedStopDeadlineTicks, 0);
        }

        private bool IsExpectedStopWindow()
        {
            return DateTime.UtcNow.Ticks <= Interlocked.Read(ref _expectedStopDeadlineTicks);
        }

        internal void BeginServiceOperation()
        {
            _serviceOpDepth++;
        }

        internal void EndServiceOperation()
        {
            if (_serviceOpDepth > 0) _serviceOpDepth--;
            ConfigHelper.InvalidateServiceCache();
            bool nowUp = Program.IsServiceRunning();
            if (nowUp)
            {
                ClearExpectedStop();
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
            if (_disposing) return;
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
                bool showActiveIcon = running && !_configStale;
                if (showActiveIcon != _trayIconActive)
                {
                    _trayIconActive = showActiveIcon;
                    _tray.Icon = showActiveIcon ? _activeIcon : _stoppedIcon;
                }
                string tip;
                if (running)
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
                ClearExpectedStop();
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

            RefreshCurrentEndpoint();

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
            if (_disposing) return;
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
                if (!Program.IsServiceRunning(includeStarting: true) && !_unexpectedStopLatched)
                    ExitCleanly();
            };
            _configForm.Show();
            _configForm.BringToFront();
            _configForm.Activate();
        }

        private void OnOpenShellDefault(object sender, EventArgs e) { OpenShell(""); }
        private void OnOpenShellUS(object sender, EventArgs e) { OpenShell("US"); }
        private void OnOpenShellSG(object sender, EventArgs e) { OpenShell("SG"); }

        internal void OpenShell(string region)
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

            if (ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath))
            {
                DialogResult dr = MessageBox.Show(
                    "检测到 app-config.json 在服务启动后已修改，运行中的服务尚未重载最新配置。\n\n是否立即重启服务重载配置后再打开终端？",
                    "xq_wintun 配置待重载",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question);
                if (dr != DialogResult.Yes) return;
                string reloadErr;
                bool reloaded;
                BeginServiceOperation();
                try
                {
                    reloaded = ConfigHelper.RestartServiceElevated(out reloadErr);
                }
                finally
                {
                    EndServiceOperation();
                }
                if (!reloaded)
                {
                    if (!string.IsNullOrEmpty(reloadErr))
                        MessageBox.Show("重载服务失败，已取消打开终端:\n" + reloadErr, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return;
                }
            }

            string host;
            int port;
            if (!ConfigHelper.TrySplitEndpoint(liveEp, out host, out port))
            {
                MessageBox.Show("规则中的代理地址格式无效: " + liveEp, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            ProbeResult up = ConfigHelper.ProbeForShell(host, port);
            if (!up.Socks5Tcp || !up.UdpAssociate)
            {
                MessageBox.Show(
                    string.Format("上游代理 {0} 握手未通过 ({1})，已拒绝打开代理终端。", liveEp, up.Error ?? "SOCKS5 TCP/UDP 不可用"),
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
                MessageBox.Show("控制脚本与托盘版本不匹配（旧版脚本不支持 -US/-SG）: " + script + "\n请重新运行 install.ps1，或从仓库复制最新的 xq_wintun.ps1 后重试。", "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            try
            {
                _lastEndpoint = liveEp;
                RefreshCurrentEndpoint();
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pwsh;
                psi.Arguments = Program.BuildShellArguments(script, region);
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
            bool wasUp = Program.IsServiceRunning();
            string err;
            bool ok;
            BeginServiceOperation();
            try
            {
                ok = wasUp
                    ? ConfigHelper.RestartServiceElevated(out err)
                    : ConfigHelper.StartServiceElevated(out err);
            }
            finally
            {
                EndServiceOperation();
            }
            if (ok)
            {
                if (_configForm != null && !_configForm.IsDisposed)
                {
                    _configForm.UpdateServiceStatusBanner(Program.IsServiceRunning(), _lastEndpoint, _configStale);
                }
                _tray.ShowBalloonTip(2000, "xq_wintun",
                    (wasUp ? "ProxiFyreService 已刷新重载 (" : "ProxiFyreService 已重新启动 (") + _lastEndpoint + ")",
                    ToolTipIcon.Info);
            }
            else if (!string.IsNullOrEmpty(err))
            {
                if (_configForm != null && !_configForm.IsDisposed)
                {
                    _configForm.UpdateServiceStatusBanner(Program.IsServiceRunning(), _lastEndpoint, _configStale);
                }
                MessageBox.Show((wasUp ? "刷新重载" : "启动") + "服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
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

        private void OnStopServiceAndExit(object sender, EventArgs e)
        {
            if (!Program.IsServiceRunning(includeStarting: true))
            {
                ExitCleanly();
                return;
            }
            MarkExpectedStop();
            string err;
            bool stopped;
            BeginServiceOperation();
            try
            {
                stopped = ConfigHelper.StopServiceElevated(out err);
            }
            finally
            {
                EndServiceOperation();
            }
            if (stopped)
            {
                ExitCleanly();
            }
            else if (!string.IsNullOrEmpty(err))
            {
                MessageBox.Show("停止服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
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

        private void ExitCleanly()
        {
            _disposing = true;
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
                try { Invalidate(GetItemRect(index, ItemBoundsPortion.Entire)); } catch { }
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
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float s = GdiHelper.GetDpiScale(this);
            using (SolidBrush baseBg = new SolidBrush(_theme.Card)) g.FillRectangle(baseBg, e.Bounds);

            bool selected = e.Item.Selected;
            bool hovered = e.ItemIndex == _hoverIndex;
            if (selected || hovered)
            {
                float mx = 4f * s;
                float my = 2f * s;
                RectangleF rowRect = new RectangleF(e.Bounds.Left + mx, e.Bounds.Top + my, Math.Max(4f, e.Bounds.Width - mx * 2f), Math.Max(4f, e.Bounds.Height - my * 2f));
                using (GraphicsPath rp = GdiHelper.CreateRoundRect(rowRect, 6f * s))
                using (SolidBrush br = new SolidBrush(selected ? _theme.ListSelected : _theme.ListHover))
                    g.FillPath(br, rp);
            }
        }

        protected override void OnDrawSubItem(DrawListViewSubItemEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            float s = GdiHelper.GetDpiScale(this);
            bool locked = e.Item.ForeColor == SystemColors.GrayText;

            if (e.ColumnIndex == 0)
            {
                int left = e.Bounds.Left + (int)Math.Round(12 * s);
                Bitmap icon = IconProvider != null ? IconProvider(e.Item) : null;
                if (icon != null)
                {
                    int iconSize = Math.Min((int)Math.Round(20 * s), Math.Max((int)Math.Round(16 * s), e.Bounds.Height - (int)Math.Round(14 * s)));
                    int top = e.Bounds.Top + (e.Bounds.Height - iconSize) / 2;
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    g.DrawImage(icon, new Rectangle(left, top, iconSize, iconSize));
                    left += iconSize + (int)Math.Round(10 * s);
                }
                Rectangle textRect = new Rectangle(left, e.Bounds.Top, Math.Max(10, e.Bounds.Right - left - (int)Math.Round(8 * s)), e.Bounds.Height);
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
            TextRenderer.DrawText(g, e.SubItem.Text, Font, subRect, _theme.TextSecondary, subFlags);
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
            Size = new Size(940, 680);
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
            ovStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            ovStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            ovStack.RowStyles.Add(new RowStyle(SizeType.AutoSize));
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
            AddPresetChip(chipRow, "Karing 全代理 · 3066", "127.0.0.1:3066");
            AddPresetChip(chipRow, "Karing 规则分流 · 16789", "127.0.0.1:16789");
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

            // 卡片 C：规则摘要与快捷操作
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

            _pageHost.Controls.Add(_overviewPage);
            _pageHost.Controls.Add(_appsPage);
            _pageHost.Controls.Add(_excludesPage);
            _pageHost.Controls.Add(_jsonPage);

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
                if (ConfirmDiscard("重新读取磁盘配置")) LoadConfigFromDisk();
                return true;
            }
            if (keyData == (Keys.Control | Keys.D1)) { SelectPage(0); return true; }
            if (keyData == (Keys.Control | Keys.D2)) { SelectPage(1); return true; }
            if (keyData == (Keys.Control | Keys.D3)) { SelectPage(2); return true; }
            if (keyData == (Keys.Control | Keys.D4)) { SelectPage(3); return true; }
            return base.ProcessCmdKey(ref msg, keyData);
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

            _navOverview.Selected = (index == 0);
            _navApps.Selected = (index == 1);
            _navExcludes.Selected = (index == 2);
            _navJson.Selected = (index == 3);

            if (index == 0)
            {
                _pageTitle.Text = "概览与上游";
                _pageSubtitle.Text = "配置上游 SOCKS5 出口地址，异步测试 TCP / UDP 能力与当前公网出口 IP";
            }
            else if (index == 1)
            {
                _pageTitle.Text = "代理程序";
                _pageSubtitle.Text = "列表中的程序及其子进程将透明走代理；启动壳是 xq_wintun 会话入口，不可移除";
            }
            else if (index == 2)
            {
                _pageTitle.Text = "排除列表";
                _pageSubtitle.Text = "列表中的程序及其子进程始终直连（按进程名或路径匹配，避免代理客户端回环）";
            }
            else
            {
                _pageTitle.Text = "高级 JSON";
                _pageSubtitle.Text = "直接编辑完整 app-config.json 原文（日志级别、DNS 等字段在此调整）";
            }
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
            _sideOpenDirBtn.ApplyTheme(theme);

            _upstreamCard.ApplyTheme(theme);
            _probeCard.ApplyTheme(theme);
            _summaryCard.ApplyTheme(theme);
            _appsCard.ApplyTheme(theme);
            _excludesCard.ApplyTheme(theme);
            _jsonCard.ApplyTheme(theme);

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
            bool healthy = _serviceRunning && !_serviceConfigStale;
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

            string title = !_serviceRunning ? "服务已停止" : (_serviceConfigStale ? "配置待重载" : "服务运行中");
            string sub = !_serviceRunning ? "点击“启动服务”或保存重载" : (_serviceConfigStale ? "磁盘已更改 · 点重启生效" : _liveEndpoint);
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
            if (!HasUnsavedChanges(_jsonEditor.Text, _savedText, EndpointEdited)) return true;
            return MessageBox.Show(this, action + "将丢弃未保存的修改，是否继续？", "xq_wintun",
                MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }

        private void OnFormClosingConfirm(object sender, FormClosingEventArgs e)
        {
            if (e.CloseReason == CloseReason.UserClosing && !ConfirmDiscard("关闭窗口"))
                e.Cancel = true;
        }

        public void UpdateServiceStatusBanner(bool running, string endpoint, bool configStale = false)
        {
            string nextEp = string.IsNullOrEmpty(endpoint) ? _liveEndpoint : endpoint;
            bool nextStale = running && configStale;
            if (_serviceBannerInitialized && running == _serviceRunning && nextStale == _serviceConfigStale &&
                string.Equals(nextEp, _liveEndpoint, StringComparison.Ordinal))
                return;
            _serviceBannerInitialized = true;
            _serviceRunning = running;
            _serviceConfigStale = nextStale;
            _liveEndpoint = nextEp;
            _toggleServiceBtn.Text = running ? "停止服务" : "启动服务";
            _toggleServiceBtn.Variant = running ? ButtonVariant.Danger : ButtonVariant.Primary;
            UpdatePresetChipStates();
            _serviceCard.Invalidate();
        }

        private void OnToggleService(object sender, EventArgs e)
        {
            bool stopping = _serviceRunning;
            if (stopping && _ctx != null) _ctx.MarkExpectedStop();
            _footerStatus.Text = stopping ? "正在停止 ProxiFyreService ..." : "正在启动 ProxiFyreService ...";
            string err;
            bool ok;
            if (_ctx != null) _ctx.BeginServiceOperation();
            try
            {
                ok = stopping
                    ? ConfigHelper.StopServiceElevated(out err)
                    : ConfigHelper.StartServiceElevated(out err);
            }
            finally
            {
                if (_ctx != null) _ctx.EndServiceOperation();
                else ConfigHelper.InvalidateServiceCache();
            }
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
                    if (_jsonEditor.Text.Length == 0 && !EndpointEdited) RefreshVisualFromJson();
                    _footerStatus.Text = "未找到配置文件: " + Program.ConfigPath;
                    UpdateDirtyIndicator();
                    return;
                }
                string raw = File.ReadAllText(Program.ConfigPath, Encoding.UTF8);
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
                _summaryLabel.Text = string.Format("代理程序 {0} 项  ·  排除列表 {1} 项  ·  地址族: 仅 IPv4 (防泄漏)  ·  默认 DNS: Direct", apps.Count, excludes.Count);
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
                ProbeResult res = ConfigHelper.ProbeSocks5AndEgress(host, port, 4000);
                if (IsDisposed || !IsHandleCreated) return;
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
            _footerStatus.Text = "正在重启 ProxiFyreService ...";
            string err;
            bool ok;
            if (_ctx != null) _ctx.BeginServiceOperation();
            try
            {
                ok = ConfigHelper.RestartServiceElevated(out err);
            }
            finally
            {
                if (_ctx != null) _ctx.EndServiceOperation();
                else ConfigHelper.InvalidateServiceCache();
            }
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
        }

        private void OnSaveAndReload(object sender, EventArgs e)
        {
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

            _footerStatus.Text = "正在写入配置并重启 ProxiFyreService ...";
            string applyErr;
            bool applied;
            if (_ctx != null) _ctx.BeginServiceOperation();
            try
            {
                applied = ConfigHelper.SaveAndReloadElevated(_jsonEditor.Text, out applyErr);
            }
            finally
            {
                if (_ctx != null) _ctx.EndServiceOperation();
                else ConfigHelper.InvalidateServiceCache();
            }
            if (applied)
            {
                _savedText = _jsonEditor.Text;
                bool nowUp = Program.IsServiceRunning();
                UpdateServiceStatusBanner(nowUp, validEp, nowUp && ConfigHelper.IsRunningServiceConfigStale(Program.ConfigPath));
                _footerStatus.Text = "已保存并成功重载 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
                UpdateDirtyIndicator();
                MessageBox.Show(
                    this,
                    "app-config.json 已保存，ProxiFyreService 重载成功！",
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
            if (entries.Count > 0) RequestAdd(entries);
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

        // 先确认单规则结构，允许编辑器补齐缺失字段。保存和启动仍需完整校验。
        private static bool TryReadSingleRule(string json, out Dictionary<string, object> root,
            out Dictionary<string, object> rule, out string error)
        {
            root = null;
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
            ArrayList proxies = root.ContainsKey("proxies") ? root["proxies"] as ArrayList : null;
            if (proxies == null || proxies.Count != 1)
            {
                error = "proxies 必须为包含 1 条规则的数组。";
                return false;
            }
            rule = proxies[0] as Dictionary<string, object>;
            if (rule == null)
            {
                error = "proxies[0] 不是有效的规则对象。";
                return false;
            }
            return HasCanonicalKeys(rule, out error, "enabled", "includeChildren", "socks5ProxyEndpoint",
                "appNames", "supportedProtocols", "supportedAddressFamilies");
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
            Dictionary<string, object> root, rule;
            if (!TryReadSingleRule(json, out root, out rule, out error))
                return false;
            if (!root.ContainsKey("bypassLan") || !(root["bypassLan"] is bool) || !(bool)root["bypassLan"])
            {
                error = "bypassLan 必须为布尔值 true。";
                return false;
            }
            if (rule.ContainsKey("enabled") && rule["enabled"] != null)
            {
                if (!(rule["enabled"] is bool) || !(bool)rule["enabled"])
                {
                    error = "enabled 必须缺省、为 null 或布尔值 true。";
                    return false;
                }
            }
            if (!rule.ContainsKey("includeChildren") || !(rule["includeChildren"] is bool) || !(bool)rule["includeChildren"])
            {
                error = "includeChildren 必须为布尔值 true。";
                return false;
            }
            if (!rule.ContainsKey("socks5ProxyEndpoint") || !(rule["socks5ProxyEndpoint"] is string))
            {
                error = "socks5ProxyEndpoint 必须为字符串。";
                return false;
            }
            string ep = (string)rule["socks5ProxyEndpoint"];
            string h;
            int p;
            if (!TrySplitEndpoint(ep, out h, out p))
            {
                error = string.Format("socks5ProxyEndpoint '{0}' 格式无效（需为无空白的 IPv4或域名:端口）。", ep);
                return false;
            }

            if (!rule.ContainsKey("appNames") || !(rule["appNames"] is ArrayList) || ((ArrayList)rule["appNames"]).Count == 0)
            {
                error = "appNames 必须为非空字符串数组。";
                return false;
            }
            ArrayList apps = (ArrayList)rule["appNames"];
            bool hasLauncher = string.IsNullOrEmpty(launcherPath);
            for (int j = 0; j < apps.Count; j++)
            {
                string appStr = apps[j] as string;
                if (appStr == null || string.IsNullOrWhiteSpace(appStr))
                {
                    error = "appNames 包含非字符串或空白项。";
                    return false;
                }
                if (!string.IsNullOrEmpty(launcherPath) && string.Equals(appStr, launcherPath, StringComparison.OrdinalIgnoreCase))
                {
                    hasLauncher = true;
                }
            }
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
                    error = "supportedProtocols 必须为字符串数组。";
                    return false;
                }
                bool hasTcp = false, hasUdp = false;
                for (int k = 0; k < protos.Count; k++)
                {
                    string pv = protos[k] as string;
                    if (pv == null)
                    {
                        error = "supportedProtocols 包含非字符串元素。";
                        return false;
                    }
                    if (string.Equals(pv, "TCP", StringComparison.OrdinalIgnoreCase)) hasTcp = true;
                    if (string.Equals(pv, "UDP", StringComparison.OrdinalIgnoreCase)) hasUdp = true;
                }
                if (!hasTcp || !hasUdp)
                {
                    error = "supportedProtocols 必须同时包含 TCP 与 UDP。";
                    return false;
                }
            }

            ArrayList addrFams = rule.ContainsKey("supportedAddressFamilies") ? (rule["supportedAddressFamilies"] as ArrayList) : null;
            if (addrFams == null || addrFams.Count != 1 || !(addrFams[0] is string) || !string.Equals((string)addrFams[0], "IPv4", StringComparison.OrdinalIgnoreCase))
            {
                error = "supportedAddressFamilies 必须固定为 [\"IPv4\"] 以防 IPv6 泄漏。";
                return false;
            }

            primaryEndpoint = ep;
            return true;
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
                        ssl.AuthenticateAsClient(targetHost);
                        byte[] httpReq = Encoding.ASCII.GetBytes("GET /cdn-cgi/trace HTTP/1.1\r\nHost: icanhazip.com\r\nUser-Agent: curl/8.0\r\nConnection: close\r\n\r\n");
                        ssl.Write(httpReq, 0, httpReq.Length);
                        using (StreamReader sr = new StreamReader(ssl, Encoding.UTF8))
                        {
                            string all = sr.ReadToEnd();
                            int bodyIdx = all.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                            if (bodyIdx >= 0)
                            {
                                string body = all.Substring(bodyIdx + 4).Trim();
                                ParseCloudflareTrace(body, out res.EgressIp, out res.EgressCountry);
                            }
                        }
                    }
                    if (string.IsNullOrEmpty(res.EgressIp))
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
                if (status != 0) return false;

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
                    if (head.UniqueProcessId.ToInt64() == processId && head.CreateTime > 0)
                    {
                        createTimeUtc = DateTime.FromFileTimeUtc(head.CreateTime);
                        return true;
                    }
                    if (head.NextEntryOffset == 0 || head.NextEntryOffset < (uint)headSize ||
                        offset + head.NextEntryOffset > validBytes)
                        break;
                    offset += head.NextEntryOffset;
                }
                return false;
            }
            catch
            {
                return false;
            }
            finally
            {
                if (buf != IntPtr.Zero) Marshal.FreeHGlobal(buf);
            }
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
            try { procs = Process.GetProcessesByName("xq-tun-run"); }
            catch { return 0; }
            foreach (Process p in procs)
            {
                try { if (p.SessionId == mySession) count++; }
                catch { }
                finally { p.Dispose(); }
            }
            return count;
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

        public static bool StartServiceElevated(out string error)
        {
            string script = @"
$ErrorActionPreference = 'Stop'
Start-Service -Name 'ProxiFyreService'
$svc = Get-Service -Name 'ProxiFyreService'
$svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
Start-Sleep -Milliseconds 400
$svc.Refresh()
if ($svc.Status -ne 'Running') {
    throw ('ProxiFyreService 未能保持 Running 状态 (当前: ' + $svc.Status + ')，请检查配置。')
}
";
            return RunElevatedPowerShell(script, out error);
        }

        public static bool RestartServiceElevated(out string error)
        {
            string script = @"
$ErrorActionPreference = 'Stop'
Restart-Service -Name 'ProxiFyreService' -Force
$svc = Get-Service -Name 'ProxiFyreService'
$svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
Start-Sleep -Milliseconds 400
$svc.Refresh()
if ($svc.Status -ne 'Running') {
    throw ('ProxiFyreService 未能保持 Running 状态 (当前: ' + $svc.Status + ')，请检查配置。')
}
";
            return RunElevatedPowerShell(script, out error);
        }

        public static bool StopServiceElevated(out string error)
        {
            string script = @"
$ErrorActionPreference = 'Stop'
Stop-Service -Name 'ProxiFyreService' -Force
$svc = Get-Service -Name 'ProxiFyreService'
$svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(10))
";
            return RunElevatedPowerShell(script, out error);
        }

        public static string BuildSaveAndReloadScript()
        {
            return @"
param([string]$StagedPath, [string]$DestPath, [string]$ErrFile)
$ErrorActionPreference = 'Stop'
try {
    Copy-Item -LiteralPath $StagedPath -Destination $DestPath -Force
    Restart-Service -Name 'ProxiFyreService' -Force
    $svc = Get-Service -Name 'ProxiFyreService'
    $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
    Start-Sleep -Milliseconds 400
    $svc.Refresh()
    if ($svc.Status -ne 'Running') {
        throw ('ProxiFyreService 未能保持 Running 状态 (当前: ' + $svc.Status + ')，请检查配置字段。')
    }
} catch {
    [System.IO.File]::WriteAllText($ErrFile, $_.Exception.Message, [System.Text.UTF8Encoding]::new($false))
    exit 1
}
";
        }

        public static bool SaveAndReloadElevated(string newJsonContent, out string error)
        {
            error = null;
            string token = Guid.NewGuid().ToString("N");
            string stagedPath = null;
            string errLogPath = null;
            string psPath = null;
            try
            {
                string tempDir = Path.Combine(Path.GetTempPath(), "xq-wintun-ui");
                Directory.CreateDirectory(tempDir);
                stagedPath = Path.Combine(tempDir, "app-config." + token + ".json");
                errLogPath = Path.Combine(tempDir, "apply-error." + token + ".txt");
                psPath = Path.Combine(tempDir, "apply-config." + token + ".ps1");

                File.WriteAllText(stagedPath, newJsonContent, new UTF8Encoding(false));
                File.WriteAllText(psPath, BuildSaveAndReloadScript(), new UTF8Encoding(true));

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "powershell.exe";
                psi.Verb = "runas";
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                psi.UseShellExecute = true;
                psi.Arguments = string.Format("-NoProfile -ExecutionPolicy Bypass -File \"{0}\" -StagedPath \"{1}\" -DestPath \"{2}\" -ErrFile \"{3}\"",
                    psPath, stagedPath, Program.ConfigPath, errLogPath);

                using (Process p = Process.Start(psi))
                {
                    if (p == null)
                    {
                        error = "未能启动提权进程。";
                        return false;
                    }
                    p.WaitForExit();
                    if (p.ExitCode != 0)
                    {
                        error = File.Exists(errLogPath)
                            ? File.ReadAllText(errLogPath, Encoding.UTF8)
                            : ("提权操作返回退出码 " + p.ExitCode);
                        return false;
                    }
                }
                return true;
            }
            catch (System.ComponentModel.Win32Exception wex)
            {
                if (wex.NativeErrorCode == 1223) // ERROR_CANCELLED (user cancelled UAC)
                {
                    error = null;
                    return false;
                }
                error = wex.Message;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
            finally
            {
                try { if (stagedPath != null && File.Exists(stagedPath)) File.Delete(stagedPath); } catch { }
                try { if (psPath != null && File.Exists(psPath)) File.Delete(psPath); } catch { }
                try { if (errLogPath != null && File.Exists(errLogPath)) File.Delete(errLogPath); } catch { }
            }
        }

        private static bool RunElevatedPowerShell(string commandBody, out string error)
        {
            error = null;
            string token = Guid.NewGuid().ToString("N");
            string psPath = null;
            string errFile = null;
            try
            {
                string tempDir = Path.Combine(Path.GetTempPath(), "xq-wintun-ui");
                Directory.CreateDirectory(tempDir);
                psPath = Path.Combine(tempDir, "svc-op." + token + ".ps1");
                errFile = Path.Combine(tempDir, "svc-err." + token + ".txt");

                string wrapped = string.Format("try {{\r\n{0}\r\n}} catch {{\r\n[System.IO.File]::WriteAllText('{1}', $_.Exception.Message)\r\nexit 1\r\n}}",
                    commandBody, errFile.Replace("'", "''"));
                File.WriteAllText(psPath, wrapped, new UTF8Encoding(true));

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "powershell.exe";
                psi.Verb = "runas";
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                psi.UseShellExecute = true;
                psi.Arguments = string.Format("-NoProfile -ExecutionPolicy Bypass -File \"{0}\"", psPath);
                using (Process p = Process.Start(psi))
                {
                    if (p == null) { error = "无法启动提权进程"; return false; }
                    p.WaitForExit();
                    if (p.ExitCode != 0)
                    {
                        error = File.Exists(errFile) ? File.ReadAllText(errFile) : ("退出码 " + p.ExitCode);
                        return false;
                    }
                }
                return true;
            }
            catch (System.ComponentModel.Win32Exception wex)
            {
                if (wex.NativeErrorCode == 1223) { error = null; return false; }
                error = wex.Message;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
            finally
            {
                try { if (psPath != null && File.Exists(psPath)) File.Delete(psPath); } catch { }
                try { if (errFile != null && File.Exists(errFile)) File.Delete(errFile); } catch { }
            }
        }
    }
}

using System;
using System.Collections;
using System.Collections.Generic;
using System.Collections.Specialized;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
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

namespace XqWinTunTray
{
    internal static class NativeMethods
    {
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        public static extern bool DestroyIcon(IntPtr handle);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr OpenProcess(int desiredAccess, bool inheritHandle, int processId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder exeName, ref int size);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr handle);
    }

    internal static class Program
    {
        public const string ServiceName = "ProxiFyreService";
        public const string ConfigPath = @"C:\Program Files\ProxiFyre\app-config.json";
        public const string OfficialUiPath = @"C:\Program Files\ProxiFyre\ProxiFyreUI.exe";
        private const string MutexName = @"Local\XqWinTunTray_Singleton_v1";
        private const string ShowEventName = @"Local\XqWinTunTray_ShowEvent_v1";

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

                try { NativeMethods.SetProcessDPIAware(); } catch { }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (TrayApplicationContext ctx = new TrayApplicationContext(openNow, ShowEventName))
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

        public static string GetXqCommonPs1Path()
        {
            string docs = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
            return Path.Combine(docs, @"PowerShell\xq_common.ps1");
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
        private readonly System.Windows.Forms.Timer _pollTimer;
        private readonly ToolStripMenuItem _statusItem;
        private readonly EventWaitHandle _showEvent;
        private readonly Thread _ipcThread;
        private volatile bool _disposing;
        private ConfigForm _configForm;
        private string _lastEndpoint = "127.0.0.1:3066";

        public TrayApplicationContext(bool openNow, string showEventName)
        {
            _activeIcon = CreateBadgeIcon();
            RefreshCurrentEndpoint();

            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);

            _statusItem = new ToolStripMenuItem(GetStatusText());
            _statusItem.Enabled = false;
            menu.Items.Add(_statusItem);
            menu.Items.Add(new ToolStripSeparator());

            ToolStripMenuItem editItem = new ToolStripMenuItem("配置代理出口与 app-config.json...", null, OnOpenConfig);
            editItem.Font = new Font(menu.Font, FontStyle.Bold);
            menu.Items.Add(editItem);

            ToolStripMenuItem shellMenu = new ToolStripMenuItem("打开透明代理终端 (xq_wintun shell)");
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("默认 (继承当前时区与语言)", null, OnOpenShellDefault));
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("US · 洛杉矶时区 · 英文 (-US)", null, OnOpenShellUS));
            shellMenu.DropDownItems.Add(new ToolStripMenuItem("SG · 新加坡时区 · 中文 (-SG)", null, OnOpenShellSG));
            menu.Items.Add(shellMenu);
            menu.Items.Add(new ToolStripMenuItem("刷新重加载配置 (Restart Service)", null, OnReloadService));
            menu.Items.Add(new ToolStripMenuItem("官方可视化管理器 (ProxiFyreUI)...", null, OnOpenOfficialUi));
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(new ToolStripMenuItem("关闭 xq_wintun (停止服务)", null, OnStopServiceAndExit));

            _tray = new NotifyIcon();
            _tray.Icon = _activeIcon;
            _tray.ContextMenuStrip = menu;
            _tray.Text = ClipTooltip("xq_wintun: 运行中 (" + _lastEndpoint + ")");
            _tray.Visible = true;
            _tray.DoubleClick += OnOpenConfig;

            // WaitShowSignalLoop 借菜单句柄切回界面线程；该句柄默认到首次右键弹出菜单才创建，这里提前创建
            IntPtr menuHandle = menu.Handle;

            _showEvent = new EventWaitHandle(false, EventResetMode.AutoReset, showEventName);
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

        private void WaitShowSignalLoop()
        {
            while (!_disposing)
            {
                try
                {
                    if (_showEvent.WaitOne(1000))
                    {
                        if (_disposing) break;
                        if (_tray != null && _tray.ContextMenuStrip != null && _tray.ContextMenuStrip.IsHandleCreated)
                        {
                            _tray.ContextMenuStrip.BeginInvoke(new MethodInvoker(ShowConfigDialog));
                        }
                    }
                }
                catch { break; }
            }
        }

        private static string ClipTooltip(string s)
        {
            if (s == null) return string.Empty;
            return s.Length > 63 ? s.Substring(0, 63) : s;
        }

        private string GetStatusText()
        {
            bool running = Program.IsServiceRunning();
            return running
                ? string.Format("● xq_wintun: 运行中 ({0})", _lastEndpoint)
                : "○ xq_wintun: 已停止";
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

            if (_statusItem != null)
                _statusItem.Text = GetStatusText();
            if (_tray != null)
                _tray.Text = ClipTooltip(Program.IsServiceRunning()
                    ? ("xq_wintun: 运行中 (" + _lastEndpoint + ")")
                    : "xq_wintun: 已停止");
        }

        private void OnPollTick(object sender, EventArgs e)
        {
            bool running = Program.IsServiceRunning();
            RefreshCurrentEndpoint();

            if (_configForm != null && !_configForm.IsDisposed)
            {
                _configForm.UpdateServiceStatusBanner(running, _lastEndpoint);
            }

            // 仅在服务停止且配置窗未打开时自动隐藏并退出，避免用户正在编辑配置时窗口突然关闭
            if (!running && (_configForm == null || _configForm.IsDisposed) &&
                !Program.IsServiceRunning(includeStarting: true))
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
                if (!Program.IsServiceRunning(includeStarting: true))
                    ExitCleanly();
            };
            _configForm.Show();
            _configForm.BringToFront();
            _configForm.Activate();
        }

        private void OnOpenShellDefault(object sender, EventArgs e) { OpenShell(""); }
        private void OnOpenShellUS(object sender, EventArgs e) { OpenShell("US"); }
        private void OnOpenShellSG(object sender, EventArgs e) { OpenShell("SG"); }

        private void OpenShell(string region)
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

            string host;
            int port;
            if (!ConfigHelper.TrySplitEndpoint(liveEp, out host, out port))
            {
                MessageBox.Show("规则中的代理地址格式无效: " + liveEp, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            ProbeResult up = ConfigHelper.ProbeLocalCapabilities(host, port, 2000);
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
            string err;
            if (ConfigHelper.RestartServiceElevated(out err))
            {
                RefreshCurrentEndpoint();
                _tray.ShowBalloonTip(2000, "xq_wintun", "ProxiFyreService 已刷新重载 (" + _lastEndpoint + ")", ToolTipIcon.Info);
            }
            else if (!string.IsNullOrEmpty(err))
            {
                MessageBox.Show("刷新重载服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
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
            string err;
            if (ConfigHelper.StopServiceElevated(out err))
            {
                ExitCleanly();
            }
            else if (!string.IsNullOrEmpty(err))
            {
                MessageBox.Show("停止服务失败:\n" + err, "xq_wintun", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void ExitCleanly()
        {
            _disposing = true;
            if (_pollTimer != null) _pollTimer.Stop();
            if (_tray != null) _tray.Visible = false;
            ExitThread();
        }

        protected override void Dispose(bool disposing)
        {
            _disposing = true;
            if (disposing)
            {
                if (_pollTimer != null) _pollTimer.Dispose();
                if (_tray != null)
                {
                    _tray.Visible = false;
                    _tray.Dispose();
                }
                if (_activeIcon != null)
                {
                    IntPtr h = _activeIcon.Handle;
                    _activeIcon.Dispose();
                    try { NativeMethods.DestroyIcon(h); } catch { }
                }
                if (_showEvent != null) _showEvent.Dispose();
            }
            base.Dispose(disposing);
        }

        public static Icon CreateBadgeIcon()
        {
            using (Bitmap bmp = new Bitmap(32, 32))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.Clear(Color.Transparent);

                    using (SolidBrush bg = new SolidBrush(Color.FromArgb(255, 15, 118, 110)))
                    using (Pen border = new Pen(Color.FromArgb(255, 45, 212, 191), 2.2f))
                    {
                        g.FillEllipse(bg, 2, 2, 28, 28);
                        g.DrawEllipse(border, 2, 2, 28, 28);
                    }

                    using (Font f = new Font("Segoe UI", 14F, FontStyle.Bold, GraphicsUnit.Pixel))
                    using (SolidBrush fg = new SolidBrush(Color.White))
                    {
                        StringFormat sf = new StringFormat();
                        sf.Alignment = StringAlignment.Center;
                        sf.LineAlignment = StringAlignment.Center;
                        g.DrawString("T", f, fg, new RectangleF(0, 1, 32, 31), sf);
                    }
                }
                IntPtr hIcon = bmp.GetHicon();
                return Icon.FromHandle(hIcon);
            }
        }
    }

    internal sealed class ConfigForm : Form
    {
        private readonly TrayApplicationContext _ctx;
        private readonly Label _statusBanner;
        private readonly ComboBox _presetBox;
        private readonly TextBox _hostBox;
        private readonly TextBox _portBox;
        private readonly Button _probeBtn;
        private readonly Label _probeResultLabel;
        private readonly CheckBox _syncPsCheck;
        private readonly TabControl _tabs;
        private readonly TabPage _appTab;
        private readonly TabPage _excludeTab;
        private readonly TabPage _jsonTab;
        private readonly EntryListPanel _appPanel;
        private readonly EntryListPanel _excludePanel;
        private readonly EntryIconCache _icons = new EntryIconCache();
        private readonly TextBox _jsonEditor;
        private readonly Label _footerStatus;
        private string _savedText = string.Empty;
        // 区分手动修改的 JSON 与列表或输入框写入的 JSON，避免切页时覆盖尚未同步的输入。
        private string _visualText = string.Empty;
        private string _syncedHost = "127.0.0.1";
        private string _syncedPort = "3066";

        public ConfigForm(TrayApplicationContext ctx)
        {
            _ctx = ctx;
            Text = "xq_wintun 配置与热重载 (ProxiFyre)";
            Size = new Size(800, 680);
            MinimumSize = new Size(700, 560);
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);
            Icon = TrayApplicationContext.CreateBadgeIcon();

            TableLayoutPanel root = new TableLayoutPanel();
            root.Dock = DockStyle.Fill;
            root.Padding = new Padding(12);
            root.ColumnCount = 1;
            root.RowCount = 4;
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            root.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            Controls.Add(root);

            // 1. Top status banner
            _statusBanner = new Label();
            _statusBanner.AutoSize = false;
            _statusBanner.Dock = DockStyle.Top;
            _statusBanner.Height = 30;
            _statusBanner.TextAlign = ContentAlignment.MiddleLeft;
            _statusBanner.Padding = new Padding(8, 0, 8, 0);
            _statusBanner.Font = new Font(Font, FontStyle.Bold);
            root.Controls.Add(_statusBanner, 0, 0);

            // 2. Upstream proxy endpoint group
            GroupBox upGroup = new GroupBox();
            upGroup.Text = "1. 上游代理出口配置 (SOCKS5 / 混合端口)";
            upGroup.Dock = DockStyle.Top;
            upGroup.AutoSize = true;
            upGroup.Padding = new Padding(10, 8, 10, 8);
            root.Controls.Add(upGroup, 0, 1);

            TableLayoutPanel upGrid = new TableLayoutPanel();
            upGrid.Dock = DockStyle.Top;
            upGrid.AutoSize = true;
            upGrid.ColumnCount = 6;
            upGrid.RowCount = 3;
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 160F));
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 80F));
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            upGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            upGroup.Controls.Add(upGrid);

            Label hostLbl = new Label();
            hostLbl.Text = "代理地址:";
            hostLbl.Anchor = AnchorStyles.Left;
            hostLbl.AutoSize = true;
            upGrid.Controls.Add(hostLbl, 0, 0);

            _hostBox = new TextBox();
            _hostBox.Dock = DockStyle.Fill;
            _hostBox.Text = _syncedHost;
            _hostBox.Leave += OnEndpointBoxLeave;
            upGrid.Controls.Add(_hostBox, 1, 0);

            Label portLbl = new Label();
            portLbl.Text = "端口:";
            portLbl.Anchor = AnchorStyles.Left;
            portLbl.AutoSize = true;
            upGrid.Controls.Add(portLbl, 2, 0);

            _portBox = new TextBox();
            _portBox.Dock = DockStyle.Fill;
            _portBox.Text = _syncedPort;
            _portBox.Leave += OnEndpointBoxLeave;
            upGrid.Controls.Add(_portBox, 3, 0);

            Label presetLbl = new Label();
            presetLbl.Text = "快捷预设:";
            presetLbl.Anchor = AnchorStyles.Left;
            presetLbl.AutoSize = true;
            upGrid.Controls.Add(presetLbl, 4, 0);

            _presetBox = new ComboBox();
            _presetBox.Dock = DockStyle.Fill;
            _presetBox.DropDownStyle = ComboBoxStyle.DropDownList;
            _presetBox.Items.Add("选择常用端口预设...");
            _presetBox.Items.Add("127.0.0.1:3066 (Karing 全代理混合端口)");
            _presetBox.Items.Add("127.0.0.1:16789 (Karing 规则分流混合端口)");
            _presetBox.Items.Add("127.0.0.1:16880 (v2rayN 本地混合端口)");
            _presetBox.SelectedIndex = 0;
            _presetBox.SelectedIndexChanged += OnPresetSelected;
            upGrid.Controls.Add(_presetBox, 5, 0);

            FlowLayoutPanel probeRow = new FlowLayoutPanel();
            probeRow.Dock = DockStyle.Fill;
            probeRow.AutoSize = true;
            probeRow.FlowDirection = FlowDirection.LeftToRight;
            probeRow.Margin = new Padding(0, 6, 0, 2);
            upGrid.SetColumnSpan(probeRow, 6);
            upGrid.Controls.Add(probeRow, 0, 1);

            _probeBtn = new Button();
            _probeBtn.Text = "探测连通性与出口 IP";
            _probeBtn.AutoSize = true;
            _probeBtn.Padding = new Padding(6, 2, 6, 2);
            _probeBtn.Click += OnProbeClicked;
            probeRow.Controls.Add(_probeBtn);

            _probeResultLabel = new Label();
            _probeResultLabel.AutoSize = true;
            _probeResultLabel.Anchor = AnchorStyles.Left;
            _probeResultLabel.Padding = new Padding(6, 6, 0, 0);
            _probeResultLabel.Text = "可点击探测验证 SOCKS5 TCP / UDP ASSOCIATE 及当前节点出口 IP";
            _probeResultLabel.ForeColor = Color.DimGray;
            probeRow.Controls.Add(_probeResultLabel);

            _syncPsCheck = new CheckBox();
            _syncPsCheck.AutoSize = true;
            _syncPsCheck.Checked = File.Exists(Program.GetXqCommonPs1Path());
            _syncPsCheck.Enabled = File.Exists(Program.GetXqCommonPs1Path());
            _syncPsCheck.Text = "保存时同步更新 PowerShell 共享配置 (xq_common.ps1 的 $XqProxyHost / $XqProxyPort)";
            upGrid.SetColumnSpan(_syncPsCheck, 6);
            upGrid.Controls.Add(_syncPsCheck, 0, 2);

            // 3. Rules group: 列表页按行编辑代理程序与排除列表，高级页保留完整 JSON
            GroupBox rulesGroup = new GroupBox();
            rulesGroup.Text = "2. ProxiFyre 规则配置 (C:\\Program Files\\ProxiFyre\\app-config.json)";
            rulesGroup.Dock = DockStyle.Fill;
            rulesGroup.Padding = new Padding(10, 8, 10, 8);
            root.Controls.Add(rulesGroup, 0, 2);

            _tabs = new TabControl();
            _tabs.Dock = DockStyle.Fill;
            rulesGroup.Controls.Add(_tabs);

            _appPanel = new EntryListPanel("这些程序及它们启动的子进程都走代理。启动壳是 xq_wintun 会话的入口，不能移除。", false, _icons);
            _appPanel.AddRequested += delegate (IList<string> entries) { EditEntries(entries, false, true); };
            _appPanel.RemoveRequested += delegate (IList<string> entries) { EditEntries(entries, false, false); };
            _appTab = new TabPage("代理程序");
            _appTab.Padding = new Padding(6);
            _appTab.UseVisualStyleBackColor = true;
            _appTab.Controls.Add(_appPanel);
            _tabs.TabPages.Add(_appTab);

            _excludePanel = new EntryListPanel("这些程序始终直连，经它们启动的子进程也不再走代理。名称按“包含”匹配。", true, _icons);
            _excludePanel.AddRequested += delegate (IList<string> entries) { EditEntries(entries, true, true); };
            _excludePanel.RemoveRequested += delegate (IList<string> entries) { EditEntries(entries, true, false); };
            _excludeTab = new TabPage("排除列表");
            _excludeTab.Padding = new Padding(6);
            _excludeTab.UseVisualStyleBackColor = true;
            _excludeTab.Controls.Add(_excludePanel);
            _tabs.TabPages.Add(_excludeTab);

            _jsonTab = new TabPage("高级 (JSON)");
            _jsonTab.Padding = new Padding(6);
            _jsonTab.UseVisualStyleBackColor = true;
            _tabs.TabPages.Add(_jsonTab);
            _tabs.Deselecting += delegate (object s, TabControlCancelEventArgs e)
            {
                if (e.TabPage == _jsonTab) RefreshAfterJsonEdit();
                else if (EndpointEdited) SyncEndpointBoxesIntoEditor(false);
            };

            TableLayoutPanel jsonLayout = new TableLayoutPanel();
            jsonLayout.Dock = DockStyle.Fill;
            jsonLayout.ColumnCount = 1;
            jsonLayout.RowCount = 2;
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            _jsonTab.Controls.Add(jsonLayout);

            FlowLayoutPanel toolRow = new FlowLayoutPanel();
            toolRow.Dock = DockStyle.Fill;
            toolRow.AutoSize = true;

            Button validateBtn = new Button();
            validateBtn.Text = "仅校验 JSON";
            validateBtn.AutoSize = true;
            validateBtn.Click += OnValidateOnly;
            toolRow.Controls.Add(validateBtn);

            Label jsonHint = new Label();
            jsonHint.AutoSize = true;
            jsonHint.Anchor = AnchorStyles.Left;
            jsonHint.Padding = new Padding(6, 6, 0, 0);
            jsonHint.ForeColor = Color.DimGray;
            jsonHint.Text = "完整配置原文；日志级别、DNS 等其余字段在这里改";
            toolRow.Controls.Add(jsonHint);

            jsonLayout.Controls.Add(toolRow, 0, 0);

            _jsonEditor = new TextBox();
            _jsonEditor.Multiline = true;
            _jsonEditor.ScrollBars = ScrollBars.Both;
            _jsonEditor.WordWrap = false;
            _jsonEditor.AcceptsTab = true;
            _jsonEditor.Dock = DockStyle.Fill;
            _jsonEditor.Font = new Font("Consolas", 10F, FontStyle.Regular);
            _jsonEditor.Leave += delegate { RefreshAfterJsonEdit(); };
            jsonLayout.Controls.Add(_jsonEditor, 0, 1);

            // 4. Bottom action bar
            TableLayoutPanel bottomBar = new TableLayoutPanel();
            bottomBar.Dock = DockStyle.Fill;
            bottomBar.AutoSize = true;
            bottomBar.ColumnCount = 5;
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            root.Controls.Add(bottomBar, 0, 3);

            _footerStatus = new Label();
            _footerStatus.AutoSize = true;
            _footerStatus.Anchor = AnchorStyles.Left;
            _footerStatus.ForeColor = Color.DimGray;
            _footerStatus.Text = "就绪";
            bottomBar.Controls.Add(_footerStatus, 0, 0);

            Button reloadDiskBtn = new Button();
            reloadDiskBtn.Text = "重新读取磁盘配置";
            reloadDiskBtn.AutoSize = true;
            reloadDiskBtn.Padding = new Padding(8, 4, 8, 4);
            reloadDiskBtn.Click += delegate
            {
                if (ConfirmDiscard("重新读取磁盘配置")) LoadConfigFromDisk();
            };
            bottomBar.Controls.Add(reloadDiskBtn, 1, 0);

            Button restartOnlyBtn = new Button();
            restartOnlyBtn.Text = "仅重启服务重载";
            restartOnlyBtn.AutoSize = true;
            restartOnlyBtn.Padding = new Padding(8, 4, 8, 4);
            restartOnlyBtn.Click += OnRestartOnly;
            bottomBar.Controls.Add(restartOnlyBtn, 2, 0);

            Button saveReloadBtn = new Button();
            saveReloadBtn.Text = "保存并刷新重加载";
            saveReloadBtn.AutoSize = true;
            saveReloadBtn.Padding = new Padding(10, 4, 10, 4);
            saveReloadBtn.Font = new Font(Font, FontStyle.Bold);
            saveReloadBtn.Click += OnSaveAndReload;
            bottomBar.Controls.Add(saveReloadBtn, 3, 0);

            Button closeBtn = new Button();
            closeBtn.Text = "关闭窗口";
            closeBtn.AutoSize = true;
            closeBtn.Padding = new Padding(8, 4, 8, 4);
            closeBtn.Click += (s, e) => Close();
            bottomBar.Controls.Add(closeBtn, 4, 0);

            FormClosing += OnFormClosingConfirm;

            LoadConfigFromDisk();
            UpdateServiceStatusBanner(Program.IsServiceRunning(), _hostBox.Text + ":" + _portBox.Text);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) _icons.Dispose();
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

        public void UpdateServiceStatusBanner(bool running, string endpoint)
        {
            if (running)
            {
                _statusBanner.Text = "● ProxiFyreService 状态: 运行中  |  当前生效上游: " + endpoint;
                _statusBanner.BackColor = Color.FromArgb(220, 252, 231);
                _statusBanner.ForeColor = Color.FromArgb(22, 101, 52);
            }
            else
            {
                _statusBanner.Text = "○ ProxiFyreService 状态: 已停止 (点击“保存并刷新重加载”或“仅重启服务重载”可启动)";
                _statusBanner.BackColor = Color.FromArgb(254, 243, 199);
                _statusBanner.ForeColor = Color.FromArgb(146, 64, 14);
            }
        }

        private void OnPresetSelected(object sender, EventArgs e)
        {
            if (_presetBox.SelectedIndex <= 0) return;
            string item = _presetBox.SelectedItem.ToString();
            int sp = item.IndexOf(' ');
            string ep = sp > 0 ? item.Substring(0, sp) : item;
            string h;
            int p;
            if (ConfigHelper.TrySplitEndpoint(ep, out h, out p))
            {
                _hostBox.Text = h;
                _portBox.Text = p.ToString();
                SyncEndpointBoxesIntoEditor(true);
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
                _footerStatus.Text = status;
            }
            catch (Exception ex)
            {
                MessageBox.Show("读取 app-config.json 失败:\n" + ex.Message, "读取失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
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
                _appTab.Text = "代理程序 (" + apps.Count + ")";
                _excludeTab.Text = "排除列表 (" + excludes.Count + ")";
            }
            else
            {
                string message = "当前配置无法按列表显示: " + error + " 请到“高级 (JSON)”页修正，或点“重新读取磁盘配置”。";
                _appPanel.SetError(message);
                _excludePanel.SetError(message);
                _appTab.Text = "代理程序";
                _excludeTab.Text = "排除列表";
            }

            _visualText = _jsonEditor.Text;
            if (!updateEndpoint) return;
            string h;
            int p;
            bool valid = ConfigHelper.TrySplitEndpoint(ConfigHelper.ExtractPrimaryEndpoint(_visualText), out h, out p);
            _hostBox.Text = _syncedHost = valid ? h : string.Empty;
            _portBox.Text = _syncedPort = valid ? p.ToString() : string.Empty;
            _presetBox.SelectedIndex = 0;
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
                _footerStatus.Text = "出口未同步，请检查高级页配置";
                if (showMsgOnError)
                    MessageBox.Show(this, "无法更新规则配置，请先到“高级 (JSON)”页修正。\n" + err, "配置错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            _jsonEditor.Text = updated;
            _visualText = _jsonEditor.Text;
            _syncedHost = host;
            _portBox.Text = _syncedPort = port.ToString();
            _footerStatus.Text = "代理出口已改为 " + newEp + "（未保存）";
            return true;
        }

        // 出口输入框失去焦点时把新地址写进配置，省去单独的“填入”步骤
        private void OnEndpointBoxLeave(object sender, EventArgs e)
        {
            _presetBox.SelectedIndex = 0;
            if (EndpointEdited) SyncEndpointBoxesIntoEditor(false);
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
            _probeResultLabel.ForeColor = Color.DimGray;
            _probeResultLabel.Text = "正在探测 " + host + ":" + port + " ...";

            ThreadPool.QueueUserWorkItem(delegate
            {
                ProbeResult res = ConfigHelper.ProbeSocks5AndEgress(host, port, 4000);
                if (IsDisposed || !IsHandleCreated) return;
                BeginInvoke(new MethodInvoker(delegate
                {
                    _probeBtn.Enabled = true;
                    if (res.Socks5Tcp)
                    {
                        _probeResultLabel.ForeColor = res.UdpAssociate ? Color.FromArgb(22, 101, 52) : Color.FromArgb(180, 83, 9);
                        _probeResultLabel.Text = string.Format("SOCKS5 TCP: OK | UDP: {0} | HTTP混合: {1} | 出口 IP: {2}",
                            res.UdpAssociate ? "OK" : "不支持",
                            res.HttpProxy ? "OK" : "否(纯SOCKS5)",
                            string.IsNullOrEmpty(res.EgressIp) ? ("未获取 (" + res.Error + ")") : res.EgressIp);
                    }
                    else
                    {
                        _probeResultLabel.ForeColor = Color.Firebrick;
                        _probeResultLabel.Text = "探测失败: " + res.Error;
                    }
                }));
            });
        }

        private void OnValidateOnly(object sender, EventArgs e)
        {
            string err;
            string ep;
            if (ConfigHelper.ValidateAppConfigJson(_jsonEditor.Text, out ep, out err))
            {
                MessageBox.Show("JSON 配置校验通过！\n主规则上游代理: " + ep, "校验通过", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            else
            {
                MessageBox.Show("配置校验未通过:\n" + err, "校验失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void OnRestartOnly(object sender, EventArgs e)
        {
            _footerStatus.Text = "正在重启 ProxiFyreService ...";
            string err;
            if (ConfigHelper.RestartServiceElevated(out err))
            {
                _ctx.RefreshCurrentEndpoint();
                UpdateServiceStatusBanner(Program.IsServiceRunning(), ConfigHelper.ExtractPrimaryEndpoint(_savedText));
                _footerStatus.Text = "服务已重启重载 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
            }
            else if (!string.IsNullOrEmpty(err))
            {
                _footerStatus.Text = "重启失败";
                MessageBox.Show("重启服务失败:\n" + err, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            else
            {
                _footerStatus.Text = "已取消 UAC 授权，未做更改";
            }
        }

        private void OnSaveAndReload(object sender, EventArgs e)
        {
            // 普通页直接校验当前输入。高级页允许先在 JSON 中修复损坏的配置。
            if (_tabs.SelectedTab == _jsonTab) RefreshAfterJsonEdit();
            if ((_tabs.SelectedTab != _jsonTab || EndpointEdited) && !SyncEndpointBoxesIntoEditor(true))
                return;

            string validEp;
            string valErr;
            if (!ConfigHelper.ValidateAppConfigJson(_jsonEditor.Text, out validEp, out valErr))
            {
                MessageBox.Show("配置校验失败，已阻止保存:\n" + valErr, "校验失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            string h;
            int p;
            bool epParsed = ConfigHelper.TrySplitEndpoint(validEp, out h, out p);

            _footerStatus.Text = "正在写入配置并重启 ProxiFyreService ...";
            string applyErr;
            if (ConfigHelper.SaveAndReloadElevated(_jsonEditor.Text, out applyErr))
            {
                _savedText = _jsonEditor.Text;
                string syncNote = string.Empty;
                if (epParsed && _syncPsCheck.Checked && File.Exists(Program.GetXqCommonPs1Path()))
                {
                    ProbeResult cap = ConfigHelper.ProbeLocalCapabilities(h, p, 1500);
                    if (cap.Socks5Tcp && cap.HttpProxy)
                    {
                        string psErr;
                        if (ConfigHelper.TryUpdateXqCommonPs1(Program.GetXqCommonPs1Path(), h, p, out psErr))
                        {
                            syncNote = "\n已同步更新 xq_common.ps1 (新开终端自动生效，旧终端执行 . $PROFILE 生效)。";
                        }
                        else
                        {
                            MessageBox.Show("服务已重载，但同步更新 xq_common.ps1 失败:\n" + psErr, "警告", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        }
                    }
                    else if (cap.Socks5Tcp && !cap.HttpProxy)
                    {
                        syncNote = "\n注意: 检测到 " + validEp + " 为纯 SOCKS5 端口（不支持 HTTP 代理），未覆盖 xq_common.ps1 以免影响普通窗口 xq_setproxy / xq_codex_update。";
                    }
                    else
                    {
                        syncNote = "\n注意: 当前未能连通 " + validEp + " 确认 HTTP 代理协议支持 (" + (cap.Error ?? "不可达") + ")，未覆盖 xq_common.ps1。";
                    }
                }

                _ctx.RefreshCurrentEndpoint();
                UpdateServiceStatusBanner(Program.IsServiceRunning(), validEp);
                _footerStatus.Text = "已保存并成功重载 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
                MessageBox.Show(
                    "app-config.json 已保存，ProxiFyreService 重载成功！" + syncNote,
                    "应用成功",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information);
            }
            else if (!string.IsNullOrEmpty(applyErr))
            {
                _ctx.RefreshCurrentEndpoint();
                UpdateServiceStatusBanner(Program.IsServiceRunning(), "未确认");
                _footerStatus.Text = "保存或重载失败";
                MessageBox.Show("保存或重载失败:\n" + applyErr, "应用失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            else
            {
                _footerStatus.Text = "已取消 UAC 授权，未做更改";
            }
        }
    }

    // 列表按行显示程序时用的文件图标缓存，取不到图标的条目用通用图标
    internal sealed class EntryIconCache : IDisposable
    {
        private readonly Dictionary<string, int> _index = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        public readonly ImageList Images = new ImageList();

        public EntryIconCache()
        {
            Images.ColorDepth = ColorDepth.Depth32Bit;
            Images.ImageSize = SystemInformation.SmallIconSize;
            Images.Images.Add(SystemIcons.Application);
        }

        public int IndexFor(string path)
        {
            int index;
            if (string.IsNullOrEmpty(path)) return 0;
            if (_index.TryGetValue(path, out index)) return index;
            index = 0;
            try
            {
                if (File.Exists(path))
                {
                    using (Icon icon = Icon.ExtractAssociatedIcon(path))
                    {
                        if (icon != null)
                        {
                            Images.Images.Add(icon);
                            index = Images.Images.Count - 1;
                        }
                    }
                }
            }
            catch { }
            _index[path] = index;
            return index;
        }

        public void Dispose()
        {
            Images.Dispose();
        }
    }

    // 按行显示一组规则条目（代理程序或排除列表）。条目通过选择文件、运行中的进程、文件夹或手动输入添加，实际修改由宿主窗口完成
    internal sealed class EntryListPanel : TableLayoutPanel
    {
        private readonly bool _forExcludes;
        private readonly EntryIconCache _icons;
        private readonly string _hintText;
        private readonly Label _hint;
        private readonly ListView _list;
        private readonly TextBox _manualBox;
        private readonly Button _removeBtn;
        private readonly List<Control> _editControls = new List<Control>();
        private string _lockedEntry;
        private bool _fittingColumns;

        public event Action<IList<string>> AddRequested;
        public event Action<IList<string>> RemoveRequested;

        public EntryListPanel(string hintText, bool forExcludes, EntryIconCache icons)
        {
            _hintText = hintText;
            _forExcludes = forExcludes;
            _icons = icons;
            Dock = DockStyle.Fill;
            ColumnCount = 2;
            RowCount = 3;
            ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));

            _hint = new Label();
            _hint.AutoSize = true;
            _hint.Dock = DockStyle.Fill;
            _hint.Margin = new Padding(3, 2, 3, 6);
            SetColumnSpan(_hint, 2);
            Controls.Add(_hint, 0, 0);

            _list = new ListView();
            _list.Dock = DockStyle.Fill;
            _list.View = View.Details;
            _list.FullRowSelect = true;
            _list.HideSelection = false;
            _list.MultiSelect = true;
            _list.ShowItemToolTips = true;
            _list.HeaderStyle = ColumnHeaderStyle.Nonclickable;
            _list.SmallImageList = icons.Images;
            _list.Columns.Add("程序 / 路径");
            _list.Columns.Add("类型");
            _list.SelectedIndexChanged += delegate { UpdateRemoveEnabled(); };
            _list.ClientSizeChanged += delegate { FitColumns(); };
            _list.KeyDown += delegate (object s, KeyEventArgs e) { if (e.KeyCode == Keys.Delete) OnRemoveSelected(s, e); };
            Controls.Add(_list, 0, 1);

            TableLayoutPanel buttons = new TableLayoutPanel();
            buttons.AutoSize = true;
            buttons.ColumnCount = 1;
            buttons.Margin = new Padding(3, 0, 0, 0);
            buttons.Controls.Add(MakeButton("添加程序文件...", OnAddFiles));
            buttons.Controls.Add(MakeButton("添加运行中的进程...", OnAddRunning));
            buttons.Controls.Add(MakeButton("添加文件夹...", OnAddFolder));
            _removeBtn = MakeButton("移除所选", OnRemoveSelected);
            buttons.Controls.Add(_removeBtn);
            Controls.Add(buttons, 1, 1);

            TableLayoutPanel manualRow = new TableLayoutPanel();
            manualRow.Dock = DockStyle.Fill;
            manualRow.AutoSize = true;
            manualRow.ColumnCount = 3;
            manualRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            manualRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            manualRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            manualRow.Margin = new Padding(0, 4, 0, 0);
            SetColumnSpan(manualRow, 2);
            Controls.Add(manualRow, 0, 2);

            Label manualLabel = new Label();
            manualLabel.AutoSize = true;
            manualLabel.Anchor = AnchorStyles.Left;
            manualLabel.Text = "手动添加（进程名、路径或通配模式）:";
            manualRow.Controls.Add(manualLabel, 0, 0);

            _manualBox = new TextBox();
            _manualBox.Dock = DockStyle.Fill;
            _manualBox.KeyDown += delegate (object s, KeyEventArgs e)
            {
                if (e.KeyCode != Keys.Enter) return;
                e.SuppressKeyPress = true;
                OnAddManual(s, e);
            };
            manualRow.Controls.Add(_manualBox, 1, 0);
            _editControls.Add(_manualBox);

            Button manualButton = new Button();
            manualButton.Text = "添加";
            manualButton.AutoSize = true;
            manualButton.Click += OnAddManual;
            manualRow.Controls.Add(manualButton, 2, 0);
            _editControls.Add(manualButton);

            SetEntries(new List<string>(), null);
        }

        private Button MakeButton(string text, EventHandler onClick)
        {
            Button button = new Button();
            button.Text = text;
            button.AutoSize = true;
            button.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            button.Padding = new Padding(6, 2, 6, 2);
            button.Click += onClick;
            _editControls.Add(button);
            return button;
        }

        public void SetEntries(IList<string> entries, string lockedEntry)
        {
            _lockedEntry = lockedEntry;
            _hint.Text = _hintText;
            _hint.ForeColor = Color.DimGray;
            _list.BeginUpdate();
            try
            {
                _list.Items.Clear();
                foreach (string entry in entries)
                {
                    bool locked = IsLocked(entry);
                    ListViewItem item = new ListViewItem(entry, _icons.IndexFor(entry));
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
        }

        // 配置解析不了时停用编辑，把原因显示在说明行
        public void SetError(string message)
        {
            _hint.Text = message;
            _hint.ForeColor = Color.Firebrick;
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
            if (_fittingColumns || _list.Columns.Count < 2) return;
            _fittingColumns = true;
            try
            {
                int typeWidth = TextRenderer.MeasureText("文件夹（路径片段）", _list.Font).Width + 24;
                _list.Columns[1].Width = typeWidth;
                _list.Columns[0].Width = Math.Max(160, _list.ClientSize.Width - typeWidth);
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
            using (ProcessPickerForm dialog = new ProcessPickerForm(_forExcludes))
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
            if (RequestAdd(new[] { text })) _manualBox.Clear();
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
        private readonly string _windowsDir;
        private readonly TextBox _filterBox;
        private readonly CheckBox _showSystemCheck;
        private readonly CheckBox _byNameCheck;
        private readonly ListView _list;
        private readonly Button _okButton;

        public readonly List<string> SelectedEntries = new List<string>();

        public ProcessPickerForm(bool forExcludes)
        {
            Text = forExcludes ? "选择始终直连的运行中进程" : "选择要走代理的运行中进程";
            Size = new Size(760, 520);
            MinimumSize = new Size(560, 360);
            StartPosition = FormStartPosition.CenterParent;
            ShowInTaskbar = false;
            MinimizeBox = false;
            Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);
            _windowsDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows).TrimEnd('\\') + "\\";
            _apps = ConfigHelper.ListRunningApps();

            TableLayoutPanel root = new TableLayoutPanel();
            root.Dock = DockStyle.Fill;
            root.Padding = new Padding(10);
            root.ColumnCount = 1;
            root.RowCount = 3;
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            root.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            root.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            Controls.Add(root);

            TableLayoutPanel filterRow = new TableLayoutPanel();
            filterRow.Dock = DockStyle.Fill;
            filterRow.AutoSize = true;
            filterRow.ColumnCount = 3;
            filterRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            filterRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            filterRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            root.Controls.Add(filterRow, 0, 0);

            Label filterLabel = new Label();
            filterLabel.AutoSize = true;
            filterLabel.Anchor = AnchorStyles.Left;
            filterLabel.Text = "筛选:";
            filterRow.Controls.Add(filterLabel, 0, 0);

            _filterBox = new TextBox();
            _filterBox.Dock = DockStyle.Fill;
            _filterBox.TextChanged += delegate { FillList(); };
            filterRow.Controls.Add(_filterBox, 1, 0);

            _showSystemCheck = new CheckBox();
            _showSystemCheck.AutoSize = true;
            _showSystemCheck.Anchor = AnchorStyles.Left;
            _showSystemCheck.Text = "显示 Windows 系统目录下的进程";
            _showSystemCheck.CheckedChanged += delegate { FillList(); };
            filterRow.Controls.Add(_showSystemCheck, 2, 0);

            _list = new ListView();
            _list.Dock = DockStyle.Fill;
            _list.View = View.Details;
            _list.FullRowSelect = true;
            _list.HideSelection = false;
            _list.MultiSelect = true;
            _list.ShowItemToolTips = true;
            _list.HeaderStyle = ColumnHeaderStyle.Nonclickable;
            _list.SmallImageList = _icons.Images;
            _list.Columns.Add("进程名", 200);
            _list.Columns.Add("实例数", 60, HorizontalAlignment.Right);
            _list.Columns.Add("路径", 440);
            _list.SelectedIndexChanged += delegate { _okButton.Enabled = _list.SelectedItems.Count > 0; };
            _list.ItemActivate += delegate { AcceptSelection(); };
            _list.ClientSizeChanged += delegate
            {
                _list.Columns[2].Width = Math.Max(200, _list.ClientSize.Width - _list.Columns[0].Width - _list.Columns[1].Width);
            };
            root.Controls.Add(_list, 0, 1);

            TableLayoutPanel bottomRow = new TableLayoutPanel();
            bottomRow.Dock = DockStyle.Fill;
            bottomRow.AutoSize = true;
            bottomRow.ColumnCount = 3;
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bottomRow.Margin = new Padding(0, 6, 0, 0);
            root.Controls.Add(bottomRow, 0, 2);

            _byNameCheck = new CheckBox();
            _byNameCheck.AutoSize = true;
            _byNameCheck.Anchor = AnchorStyles.Left;
            _byNameCheck.Text = "只按进程名匹配（不限安装路径）";
            bottomRow.Controls.Add(_byNameCheck, 0, 0);

            _okButton = new Button();
            _okButton.Text = "添加所选";
            _okButton.AutoSize = true;
            _okButton.Padding = new Padding(10, 4, 10, 4);
            _okButton.Click += delegate { AcceptSelection(); };
            bottomRow.Controls.Add(_okButton, 1, 0);

            Button cancelButton = new Button();
            cancelButton.Text = "取消";
            cancelButton.AutoSize = true;
            cancelButton.Padding = new Padding(8, 4, 8, 4);
            cancelButton.DialogResult = DialogResult.Cancel;
            bottomRow.Controls.Add(cancelButton, 2, 0);

            AcceptButton = _okButton;
            CancelButton = cancelButton;
            FillList();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) _icons.Dispose();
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
                    ListViewItem item = new ListViewItem(app.Name, _icons.IndexFor(app.FilePath));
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

        public static bool TryUpdateXqCommonPs1(string ps1Path, string host, int port, out string error)
        {
            error = null;
            try
            {
                string text = File.ReadAllText(ps1Path, Encoding.UTF8);
                text = Regex.Replace(text, "(?m)^(\\$XqProxyHost\\s*=\\s*\")([^\"]*)(\")", "${1}" + host + "${3}");
                text = Regex.Replace(text, "(?m)^(\\$XqProxyPort\\s*=\\s*)(\\d+)", "${1}" + port.ToString());
                File.WriteAllText(ps1Path, text, new UTF8Encoding(true));
                return true;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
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

        public static ProbeResult ProbeLocalCapabilities(string host, int port, int timeoutMs)
        {
            ProbeResult res = new ProbeResult();
            try
            {
                using (TcpClient c1 = new TcpClient())
                {
                    IAsyncResult ar = c1.BeginConnect(host, port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(timeoutMs))
                    {
                        res.Error = "TCP 连接超时";
                        return res;
                    }
                    c1.EndConnect(ar);
                    NetworkStream s1 = c1.GetStream();
                    s1.ReadTimeout = timeoutMs;
                    s1.WriteTimeout = timeoutMs;

                    s1.Write(new byte[] { 0x05, 0x01, 0x00 }, 0, 3);
                    byte[] gResp = new byte[2];
                    if (s1.Read(gResp, 0, 2) < 2 || gResp[0] != 0x05 || gResp[1] != 0x00)
                    {
                        res.Error = "SOCKS5 无认证握手被拒绝";
                        return res;
                    }
                    res.Socks5Tcp = true;

                    byte[] udpReq = new byte[] { 0x05, 0x03, 0x00, 0x01, 0, 0, 0, 0, 0, 0 };
                    s1.Write(udpReq, 0, udpReq.Length);
                    byte[] uResp = new byte[32];
                    int ur = s1.Read(uResp, 0, uResp.Length);
                    res.UdpAssociate = (ur >= 10 && uResp[0] == 0x05 && uResp[1] == 0x00);
                    if (!res.UdpAssociate) res.Error = "UDP ASSOCIATE 不支持或被拒绝";
                }

                // 轻量探测同一端口是否支持 HTTP 代理 (混合端口 vs 纯 SOCKS5)
                int httpTimeout = Math.Min(timeoutMs, 1000);
                try
                {
                    using (TcpClient ch = new TcpClient())
                    {
                        IAsyncResult arh = ch.BeginConnect(host, port, null, null);
                        if (arh.AsyncWaitHandle.WaitOne(httpTimeout))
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
                catch { }
            }
            catch (Exception ex)
            {
                res.Error = ex.Message;
            }
            return res;
        }

        public static ProbeResult ProbeSocks5AndEgress(string host, int port, int timeoutMs)
        {
            ProbeResult res = ProbeLocalCapabilities(host, port, timeoutMs);
            if (!res.Socks5Tcp)
                return res;

            try
            {
                // 2. Query egress public IP via SOCKS5 CONNECT -> icanhazip.com:443
                using (TcpClient c2 = new TcpClient())
                {
                    IAsyncResult ar2 = c2.BeginConnect(host, port, null, null);
                    if (!ar2.AsyncWaitHandle.WaitOne(timeoutMs))
                    {
                        res.Error = "出口探测连接超时";
                        return res;
                    }
                    c2.EndConnect(ar2);
                    NetworkStream s2 = c2.GetStream();
                    s2.ReadTimeout = timeoutMs;
                    s2.WriteTimeout = timeoutMs;

                    s2.Write(new byte[] { 0x05, 0x01, 0x00 }, 0, 3);
                    byte[] r2 = new byte[2];
                    s2.Read(r2, 0, 2);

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
                    s2.Write(connReq, 0, connReq.Length);

                    byte[] cResp = new byte[64];
                    int cr = s2.Read(cResp, 0, cResp.Length);
                    if (cr < 4 || cResp[0] != 0x05 || cResp[1] != 0x00)
                    {
                        res.Error = "SOCKS5 CONNECT icanhazip.com:443 失败";
                        return res;
                    }

                    using (SslStream ssl = new SslStream(s2, false))
                    {
                        ssl.AuthenticateAsClient(targetHost);
                        byte[] httpReq = Encoding.ASCII.GetBytes("GET / HTTP/1.1\r\nHost: icanhazip.com\r\nUser-Agent: curl/8.0\r\nConnection: close\r\n\r\n");
                        ssl.Write(httpReq, 0, httpReq.Length);
                        using (StreamReader sr = new StreamReader(ssl, Encoding.UTF8))
                        {
                            string all = sr.ReadToEnd();
                            int bodyIdx = all.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                            if (bodyIdx >= 0)
                            {
                                string body = all.Substring(bodyIdx + 4).Trim();
                                string[] lines = body.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                                if (lines.Length > 0) res.EgressIp = lines[0].Trim();
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                res.Error = ex.Message;
            }
            return res;
        }

        public static bool RestartServiceElevated(out string error)
        {
            string script = @"
$ErrorActionPreference = 'Stop'
Restart-Service -Name 'ProxiFyreService' -Force
$svc = Get-Service -Name 'ProxiFyreService'
$svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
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
            string tempDir = Path.Combine(Path.GetTempPath(), "xq-wintun-ui");
            Directory.CreateDirectory(tempDir);
            string stagedPath = Path.Combine(tempDir, "app-config.staged.json");
            string errLogPath = Path.Combine(tempDir, "apply-error.txt");
            if (File.Exists(errLogPath)) File.Delete(errLogPath);

            File.WriteAllText(stagedPath, newJsonContent, new UTF8Encoding(false));

            string psPath = Path.Combine(tempDir, "apply-config.ps1");
            string psCode = BuildSaveAndReloadScript();
            File.WriteAllText(psPath, psCode, new UTF8Encoding(true));

            try
            {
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
                try { if (File.Exists(stagedPath)) File.Delete(stagedPath); } catch { }
                try { if (File.Exists(psPath)) File.Delete(psPath); } catch { }
            }
        }

        private static bool RunElevatedPowerShell(string commandBody, out string error)
        {
            error = null;
            string tempDir = Path.Combine(Path.GetTempPath(), "xq-wintun-ui");
            Directory.CreateDirectory(tempDir);
            string psPath = Path.Combine(tempDir, "svc-op.ps1");
            string errFile = Path.Combine(tempDir, "svc-err.txt");
            if (File.Exists(errFile)) File.Delete(errFile);

            string wrapped = string.Format("try {{\r\n{0}\r\n}} catch {{\r\n[System.IO.File]::WriteAllText('{1}', $_.Exception.Message)\r\nexit 1\r\n}}",
                commandBody, errFile.Replace("'", "''"));
            File.WriteAllText(psPath, wrapped, new UTF8Encoding(true));

            try
            {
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
                try { if (File.Exists(psPath)) File.Delete(psPath); } catch { }
            }
        }
    }
}

using System;
using System.Collections;
using System.Collections.Generic;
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

            menu.Items.Add(new ToolStripMenuItem("打开透明代理终端 (xq_wintun shell)", null, OnOpenShell));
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

        private void OnOpenShell(object sender, EventArgs e)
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

            try
            {
                _lastEndpoint = liveEp;
                RefreshCurrentEndpoint();
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = launcher;
                psi.UseShellExecute = false;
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
        private readonly Button _applyEndpointBtn;
        private readonly Label _probeResultLabel;
        private readonly CheckBox _syncPsCheck;
        private readonly TextBox _jsonEditor;
        private readonly Label _footerStatus;

        public ConfigForm(TrayApplicationContext ctx)
        {
            _ctx = ctx;
            Text = "xq_wintun 配置与热重载 (ProxiFyre)";
            Size = new Size(760, 640);
            MinimumSize = new Size(680, 520);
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
            _hostBox.Text = "127.0.0.1";
            upGrid.Controls.Add(_hostBox, 1, 0);

            Label portLbl = new Label();
            portLbl.Text = "端口:";
            portLbl.Anchor = AnchorStyles.Left;
            portLbl.AutoSize = true;
            upGrid.Controls.Add(portLbl, 2, 0);

            _portBox = new TextBox();
            _portBox.Dock = DockStyle.Fill;
            _portBox.Text = "3066";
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

            _applyEndpointBtn = new Button();
            _applyEndpointBtn.Text = "填入下方 JSON";
            _applyEndpointBtn.AutoSize = true;
            _applyEndpointBtn.Padding = new Padding(6, 2, 6, 2);
            _applyEndpointBtn.Click += OnApplyEndpointToJson;
            probeRow.Controls.Add(_applyEndpointBtn);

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

            // 3. JSON Editor group
            GroupBox jsonGroup = new GroupBox();
            jsonGroup.Text = "2. ProxiFyre 规则配置 (C:\\Program Files\\ProxiFyre\\app-config.json)";
            jsonGroup.Dock = DockStyle.Fill;
            jsonGroup.Padding = new Padding(10, 8, 10, 8);
            root.Controls.Add(jsonGroup, 0, 2);

            TableLayoutPanel jsonLayout = new TableLayoutPanel();
            jsonLayout.Dock = DockStyle.Fill;
            jsonLayout.ColumnCount = 1;
            jsonLayout.RowCount = 2;
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            jsonLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            jsonGroup.Controls.Add(jsonLayout);

            FlowLayoutPanel toolRow = new FlowLayoutPanel();
            toolRow.Dock = DockStyle.Fill;
            toolRow.AutoSize = true;

            Button addAppBtn = new Button();
            addAppBtn.Text = "+ 选择程序 (.exe) 加入代理规则...";
            addAppBtn.AutoSize = true;
            addAppBtn.Click += OnAddAppExe;
            toolRow.Controls.Add(addAppBtn);

            Button reloadDiskBtn = new Button();
            reloadDiskBtn.Text = "重新读取磁盘配置";
            reloadDiskBtn.AutoSize = true;
            reloadDiskBtn.Click += (s, e) => LoadConfigFromDisk();
            toolRow.Controls.Add(reloadDiskBtn);

            Button validateBtn = new Button();
            validateBtn.Text = "仅校验 JSON";
            validateBtn.AutoSize = true;
            validateBtn.Click += OnValidateOnly;
            toolRow.Controls.Add(validateBtn);

            jsonLayout.Controls.Add(toolRow, 0, 0);

            _jsonEditor = new TextBox();
            _jsonEditor.Multiline = true;
            _jsonEditor.ScrollBars = ScrollBars.Both;
            _jsonEditor.WordWrap = false;
            _jsonEditor.AcceptsTab = true;
            _jsonEditor.Dock = DockStyle.Fill;
            _jsonEditor.Font = new Font("Consolas", 10F, FontStyle.Regular);
            jsonLayout.Controls.Add(_jsonEditor, 0, 1);

            // 4. Bottom action bar
            TableLayoutPanel bottomBar = new TableLayoutPanel();
            bottomBar.Dock = DockStyle.Fill;
            bottomBar.AutoSize = true;
            bottomBar.ColumnCount = 4;
            bottomBar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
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

            Button restartOnlyBtn = new Button();
            restartOnlyBtn.Text = "仅重启服务重载";
            restartOnlyBtn.AutoSize = true;
            restartOnlyBtn.Padding = new Padding(8, 4, 8, 4);
            restartOnlyBtn.Click += OnRestartOnly;
            bottomBar.Controls.Add(restartOnlyBtn, 1, 0);

            Button saveReloadBtn = new Button();
            saveReloadBtn.Text = "保存并刷新重加载";
            saveReloadBtn.AutoSize = true;
            saveReloadBtn.Padding = new Padding(10, 4, 10, 4);
            saveReloadBtn.Font = new Font(Font, FontStyle.Bold);
            saveReloadBtn.Click += OnSaveAndReload;
            bottomBar.Controls.Add(saveReloadBtn, 2, 0);

            Button closeBtn = new Button();
            closeBtn.Text = "关闭窗口";
            closeBtn.AutoSize = true;
            closeBtn.Padding = new Padding(8, 4, 8, 4);
            closeBtn.Click += (s, e) => Close();
            bottomBar.Controls.Add(closeBtn, 3, 0);

            LoadConfigFromDisk();
            UpdateServiceStatusBanner(Program.IsServiceRunning(), _hostBox.Text + ":" + _portBox.Text);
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
                SyncEndpointBoxesIntoEditor(false);
            }
        }

        private void LoadConfigFromDisk()
        {
            try
            {
                if (!File.Exists(Program.ConfigPath))
                {
                    _footerStatus.Text = "未找到配置文件: " + Program.ConfigPath;
                    return;
                }
                string raw = File.ReadAllText(Program.ConfigPath, Encoding.UTF8);
                _jsonEditor.Text = raw.Replace("\r\n", "\n").Replace("\n", "\r\n");

                string ep = ConfigHelper.ExtractPrimaryEndpoint(raw);
                string h;
                int p;
                if (ConfigHelper.TrySplitEndpoint(ep, out h, out p))
                {
                    _hostBox.Text = h;
                    _portBox.Text = p.ToString();
                }
                _footerStatus.Text = "已加载磁盘配置 (" + DateTime.Now.ToString("HH:mm:ss") + ")";
            }
            catch (Exception ex)
            {
                MessageBox.Show("读取 app-config.json 失败:\n" + ex.Message, "读取失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private bool SyncEndpointBoxesIntoEditor(bool showMsgOnError)
        {
            string host = (_hostBox.Text ?? string.Empty).Trim();
            int port;
            if (string.IsNullOrEmpty(host) || !int.TryParse((_portBox.Text ?? string.Empty).Trim(), out port) || port < 1 || port > 65535)
            {
                if (showMsgOnError)
                    MessageBox.Show("代理地址或端口无效（端口范围 1~65535）。", "参数错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            string newEp = host + ":" + port.ToString();
            string updated;
            string err;
            if (!ConfigHelper.TryReplacePrimaryEndpoint(_jsonEditor.Text, newEp, out updated, out err))
            {
                if (showMsgOnError)
                    MessageBox.Show("无法写入 JSON 编辑器（请先修正 JSON 语法）:\n" + err, "JSON 错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            _jsonEditor.Text = updated;
            _footerStatus.Text = "已将代理出口 " + newEp + " 填入 JSON 编辑器（尚未保存）";
            return true;
        }

        private void OnApplyEndpointToJson(object sender, EventArgs e)
        {
            SyncEndpointBoxesIntoEditor(true);
        }

        private void OnProbeClicked(object sender, EventArgs e)
        {
            string host = (_hostBox.Text ?? string.Empty).Trim();
            int port;
            if (string.IsNullOrEmpty(host) || !int.TryParse((_portBox.Text ?? string.Empty).Trim(), out port) || port < 1 || port > 65535)
            {
                MessageBox.Show("请输入有效的代理地址与端口（1~65535）。", "参数无效", MessageBoxButtons.OK, MessageBoxIcon.Warning);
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

        private void OnAddAppExe(object sender, EventArgs e)
        {
            using (OpenFileDialog dlg = new OpenFileDialog())
            {
                dlg.Title = "选择要加入透明代理规则的主程序 (.exe)";
                dlg.Filter = "可执行程序 (*.exe)|*.exe|所有文件 (*.*)|*.*";
                if (dlg.ShowDialog(this) != DialogResult.OK) return;

                string updated;
                string err;
                if (!ConfigHelper.TryAddAppToFirstRule(_jsonEditor.Text, dlg.FileName, out updated, out err))
                {
                    MessageBox.Show("添加程序失败:\n" + err, "JSON 错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
                _jsonEditor.Text = updated;
                _footerStatus.Text = "已添加 " + Path.GetFileName(dlg.FileName) + " 到规则（请点击“保存并刷新重加载”生效）";
            }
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
                UpdateServiceStatusBanner(Program.IsServiceRunning(), _hostBox.Text + ":" + _portBox.Text);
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
            // 若上方输入框与当前 JSON 第一条规则不同，先询问或自动同步
            string curEpInJson = ConfigHelper.ExtractPrimaryEndpoint(_jsonEditor.Text);
            string boxHost = (_hostBox.Text ?? string.Empty).Trim();
            int boxPort;
            if (!string.IsNullOrEmpty(boxHost) && int.TryParse((_portBox.Text ?? string.Empty).Trim(), out boxPort) && boxPort >= 1 && boxPort <= 65535)
            {
                string boxEp = boxHost + ":" + boxPort;
                if (!string.IsNullOrEmpty(curEpInJson) && !string.Equals(curEpInJson, boxEp, StringComparison.OrdinalIgnoreCase))
                {
                    DialogResult dr = MessageBox.Show(
                        string.Format("上方代理出口输入框为 {0}，而 JSON 中为 {1}。\n是否按上方输入框 ({0}) 更新 JSON 后保存？", boxEp, curEpInJson),
                        "代理出口不一致",
                        MessageBoxButtons.YesNoCancel,
                        MessageBoxIcon.Question);
                    if (dr == DialogResult.Cancel) return;
                    if (dr == DialogResult.Yes)
                    {
                        if (!SyncEndpointBoxesIntoEditor(true)) return;
                    }
                }
            }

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
            if (epParsed)
            {
                _hostBox.Text = h;
                _portBox.Text = p.ToString();
            }

            _footerStatus.Text = "正在写入配置并重启 ProxiFyreService ...";
            string applyErr;
            if (ConfigHelper.SaveAndReloadElevated(_jsonEditor.Text, out applyErr))
            {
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
                UpdateServiceStatusBanner(Program.IsServiceRunning(), validEp);
                _footerStatus.Text = "保存或重载失败";
                MessageBox.Show("保存或重载失败:\n" + applyErr, "应用失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            else
            {
                _footerStatus.Text = "已取消 UAC 授权，未做更改";
            }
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
            int p;
            if (!int.TryParse(m.Groups[2].Value, out p) || p < 1 || p > 65535)
                return false;
            host = m.Groups[1].Value;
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
            if (!HasCanonicalKeys(root, out error, "bypassLan", "proxies"))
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

            bool exists = false;
            foreach (object item in apps)
            {
                if (string.Equals(item as string, exePath, StringComparison.OrdinalIgnoreCase))
                {
                    exists = true;
                    break;
                }
            }
            if (!exists) apps.Add(exePath);
            string candidate = exists ? json : FormatJsonIndented(root);
            string ep;
            if (!ValidateAppConfigJson(candidate, out ep, out error))
                return false;

            updatedJson = candidate;
            return true;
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

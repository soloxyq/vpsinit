// Compiled together with xq-tun-tray.cs so the offline tests use the real Framework helpers.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.Serialization;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using XqWinTunTray;

internal static class TrayTests
{
    public class Fixture
    {
        public string Label { get; set; }
        public string Json { get; set; }
        public bool Valid { get; set; }
        public bool Repair { get; set; }
        public string[] OriginalApps { get; set; }
    }

    private static readonly string Launcher = Program.GetLauncherPath();

    private static void Check(bool ok, string message)
    {
        if (!ok) throw new Exception(message);
    }

    private static void CheckConfig(Fixture test)
    {
        string endpoint, error, edited, duplicate;
        List<string> apps, excludes;
        Check(ConfigHelper.ValidateAppConfigJson(test.Json, out endpoint, out error) == test.Valid,
              "Tray validation differs for " + test.Label + ": " + error);
        if (test.Label.Contains("exclud"))
            Check(ConfigHelper.TryReadEntryLists(test.Json, out apps, out excludes, out error) == test.Valid,
                  "Tray list and save validation differ for " + test.Label);
        Check(ConfigHelper.TryAddAppToFirstRule(test.Json, Launcher, out edited, out error) == (test.Valid || test.Repair),
              "Add launcher for " + test.Label + ": " + error);
        if (!test.Repair) return;

        Check(ConfigHelper.TryReadEntryLists(edited, out apps, out excludes, out error) &&
              apps.SequenceEqual((test.OriginalApps ?? new string[0]).Concat(new[] { Launcher })),
              "Repair lost entries for " + test.Label);
        Check(ConfigHelper.TryAddAppToFirstRule(edited, Launcher.ToUpperInvariant(), out duplicate, out error) &&
              duplicate == edited, "Duplicate launcher");
        Check(!ConfigHelper.TryAddAppToFirstRule(test.Json, "another.exe", out edited, out error),
              "Accepted missing launcher for " + test.Label);
    }

    private static void CheckListEdits(JavaScriptSerializer serializer)
    {
        var rule = new {
            enabled = true, includeChildren = true, appNames = new[] { Launcher, "WeChat.exe", "wechat.exe" },
            socks5ProxyEndpoint = "127.0.0.1:3066", supportedAddressFamilies = new[] { "IPv4" }
        };
        string json = serializer.Serialize(new {
            bypassLan = true, proxies = new[] { rule }, excludes = new[] { "ONE.exe", "one.exe", "keep.exe" }
        });
        const string extra = @"C:\[Dev]\Other App.exe";
        string error, edited;
        List<string> apps, excludes;
        Check(ConfigHelper.TryRemoveAppFromFirstRule(json, "WECHAT.EXE", out json, out error), error);
        Check(ConfigHelper.TryRemoveExclude(json, "one.exe", out json, out error), error);
        Check(ConfigHelper.TryAddExclude(json, extra, out json, out error), error);
        Check(ConfigHelper.TryAddExclude(json, extra.ToLowerInvariant(), out edited, out error) && edited == json,
              "Duplicate exclude");
        Check(ConfigHelper.TryReadEntryLists(json, out apps, out excludes, out error) &&
              apps.SequenceEqual(new[] { Launcher }) && excludes.SequenceEqual(new[] { "keep.exe", extra }),
              "Unexpected entries after list edits");
        Check(!ConfigHelper.TryRemoveAppFromFirstRule(json, Launcher.ToUpperInvariant(), out edited, out error),
              "Launcher removed");

        // Multi-rule preservation: editing primary rule endpoint or apps must preserve proxies[1..N] intact
        string slotExe = ConfigHelper.GetRouteLauncherPath(17001, Launcher);
        var slotRule = new {
            id = "xq-slot-17001", enabled = true, includeChildren = true, appNames = new[] { slotExe },
            socks5ProxyEndpoint = "127.0.0.1:17001", supportedProtocols = new[] { "TCP", "UDP" }, supportedAddressFamilies = new[] { "IPv4" }
        };
        string multiJson = serializer.Serialize(new {
            bypassLan = true, proxies = new object[] { rule, slotRule }, excludes = new[] { "keep.exe" }
        });
        Check(ConfigHelper.TryReplacePrimaryEndpoint(multiJson, "127.0.0.1:16789", out multiJson, out error),
              "Primary endpoint replace failed on multi-rule config: " + error);
        Check(ConfigHelper.TryAddAppToFirstRule(multiJson, "ms-teams.exe", out multiJson, out error),
              "Add app to primary rule failed on multi-rule config: " + error);
        string foundEp, foundSlot;
        Check(ConfigHelper.TryFindRouteLauncher(multiJson, 17001, Launcher, out foundEp, out foundSlot) &&
              foundEp == "127.0.0.1:17001" && string.Equals(foundSlot, slotExe, StringComparison.OrdinalIgnoreCase),
              "Editing primary rule lost secondary route slot proxies[1]");
    }

    private static void CheckForm()
    {
        var exit = new TrayExitConfirmation();
        int finished = 0;
        bool shouldExit = exit.Confirm(delegate
        {
            exit.Complete(delegate { finished++; });
            Check(finished == 0, "A result was shown over the exit confirmation");
            return false;
        });
        Check(!shouldExit && finished == 1, "Cancelling exit lost or repeated the deferred result");
        shouldExit = exit.Confirm(delegate
        {
            exit.Complete(delegate { finished++; });
            return true;
        });
        Check(shouldExit && finished == 1, "Confirmed exit invoked the discarded form callback");
        exit.Complete(delegate { finished++; });
        Check(finished == 2, "A later completion was lost or an old result was replayed");

        int prompts = 0, stops = 0;
        bool discard = false;
        Func<bool> prompt = delegate
        {
            prompts++;
            Check(!exit.ConfirmDiscard(delegate { throw new Exception("Nested discard prompt"); }),
                  "A nested exit was allowed during discard confirmation");
            return discard;
        };
        Action stop = delegate { stops++; };
        Check(!exit.TryBeginStop(prompt, stop) && prompts == 1 && stops == 0 && !exit.StoppingForExit,
              "Declining discard started a service stop or locked the draft");
        discard = true;
        Check(exit.TryBeginStop(prompt, stop) && prompts == 2 && stops == 1 && exit.StoppingForExit,
              "Confirmed discard did not start exactly one stop");
        Check(exit.ConfirmDiscard(prompt) && prompts == 2, "Exit asked twice about the same draft");
        exit.CancelStop();
        discard = false;
        Check(!exit.ConfirmDiscard(prompt) && prompts == 3,
              "Cancelled elevation left a stale discard confirmation");
        int busyPrompts = 0;
        Func<bool> busyPrompt = delegate { busyPrompts++; return true; };
        Check(exit.ConfirmDiscard(prompt, busyPrompt) && busyPrompts == 1 && prompts == 3,
              "A busy menu click after cancellation asked twice about the draft");
        Check(exit.Confirm(delegate
        {
            Check(!exit.TryBeginStop(prompt, stop) && !exit.ConfirmDiscard(prompt) &&
                  !exit.ConfirmDiscard(prompt, busyPrompt), "Tray exit reentered a form discard prompt");
            exit.Complete(delegate { finished++; });
            Check(finished == 2, "Completion interrupted a form discard prompt");
            return true;
        }, exitOnYes: false), "Form discard was not confirmed");
        Check(finished == 3 && prompts == 3 && stops == 1 && busyPrompts == 1,
              "Form discard lost a completion or allowed a nested tray action");
        Check(!exit.ConfirmDiscard(prompt) && prompts == 4, "Form discard blocked a later exit prompt");

        string host;
        int port;
        foreach (string input in new[] { "99999", "abc", "", "0", " 80", "1", "3066", "65535" })
            Check(ConfigForm.TryReadEndpointInput("127.0.0.1", input, out host, out port) ==
                  (input == "1" || input == "3066" || input == "65535"), "Port validation failed for " + input);
        foreach (string address in new[] { "", "bad host", "http://localhost", "example/path" })
            Check(!ConfigForm.TryReadEndpointInput(address, "3066", out host, out port), "Invalid host " + address);
        Check(ConfigForm.HasUnsavedChanges("a", "a", true) && ConfigForm.HasUnsavedChanges("b", "a", false) &&
              !ConfigForm.HasUnsavedChanges("a", "a", false), "Pending edits lost or flagged incorrectly");
        Check(ConfigHelper.IsBroadFolder(Path.Combine(Environment.SystemDirectory, "**")) &&
              ConfigHelper.IsBroadFolder(@"C:\**") && !ConfigHelper.IsBroadFolder(@"C:\Apps\Example\**"),
              "Unexpected broad folder classification");
        Check(ConfigHelper.FindShellHostMatch("cmd*.exe", false) == "cmd.exe" &&
              ConfigHelper.FindShellHostMatch("PWS?.exe", true) == "pwsh.exe" &&
              ConfigHelper.FindShellHostMatch("editor.exe", false) == null, "Unexpected shell warning");

        string ip, loc;
        ConfigHelper.ParseCloudflareTrace("h=icanhazip.com\nip=198.51.100.7\nloc=US\n", out ip, out loc);
        Check(ip == "198.51.100.7" && loc == "US", "Failed to parse Cloudflare trace");
        Check(ConfigHelper.FormatCountryLabel(loc) == "US · 美国" &&
              ConfigHelper.FormatCountryLabel("sg") == "SG · 新加坡" &&
              ConfigHelper.FormatCountryLabel("XX") == "XX", "Unexpected country label formatting");
        ConfigHelper.ParseCloudflareTrace("ip=203.0.113.9\nloc=XX\n", out ip, out loc);
        Check(ip == "203.0.113.9" && loc == null, "Unknown XX country code should be omitted");
        ConfigHelper.ParseCloudflareTrace("203.0.113.10\n", out ip, out loc);
        Check(ip == "203.0.113.10" && loc == null, "Plain IP fallback failed");

        string formatted, fmtErr;
        Check(ConfigHelper.TryFormatAppConfigJson("{\"bypassLan\":true,\"proxies\":[{\"socks5ProxyEndpoint\":\"127.0.0.1:3066\"}]}", out formatted, out fmtErr),
              "Valid JSON should format: " + fmtErr);
        Check(formatted.IndexOf("\r\n  \"bypassLan\": true,", StringComparison.Ordinal) >= 0,
              "Formatted JSON missing expected indentation");
        Check(!ConfigHelper.TryFormatAppConfigJson("{bad", out formatted, out fmtErr) && !string.IsNullOrEmpty(fmtErr),
              "Malformed JSON should be rejected");
        Check(!ConfigHelper.TryFormatAppConfigJson("[1,2]", out formatted, out fmtErr) && !string.IsNullOrEmpty(fmtErr),
              "Top-level JSON array should be rejected");
        Check(!ConfigHelper.TryFormatAppConfigJson("   ", out formatted, out fmtErr) && !string.IsNullOrEmpty(fmtErr),
              "Blank JSON should be rejected");

        string dropRoot = Path.Combine(Path.GetTempPath(), "xq-drop-" + Guid.NewGuid().ToString("N"));
        string dropSub = Path.Combine(dropRoot, "Apps");
        string dropExe = Path.Combine(dropRoot, "tool.exe");
        Directory.CreateDirectory(dropSub);
        try
        {
            File.WriteAllText(dropExe, "");
            var normalized = ConfigHelper.NormalizeDroppedPaths(new[]
            {
                "", "  ", dropExe, dropExe.ToUpperInvariant(), dropSub, dropSub + "\\"
            });
            Check(normalized.Count == 2 &&
                  string.Equals(normalized[0], dropExe, StringComparison.OrdinalIgnoreCase) &&
                  string.Equals(normalized[1], dropSub + @"\**", StringComparison.OrdinalIgnoreCase),
                  "Dropped paths should keep files, normalize folders to \\** and deduplicate");
        }
        finally
        {
            Directory.Delete(dropRoot, true);
        }

        // Stale-config timestamp comparison and kernel process creation time lookup
        DateTime baseUtc = new DateTime(2026, 12, 15, 12, 0, 0, DateTimeKind.Utc);
        Check(!ConfigHelper.IsConfigTimestampStale(baseUtc, baseUtc) &&
              !ConfigHelper.IsConfigTimestampStale(baseUtc.AddMilliseconds(450), baseUtc) &&
              !ConfigHelper.IsConfigTimestampStale(baseUtc.AddSeconds(-3), baseUtc) &&
              ConfigHelper.IsConfigTimestampStale(baseUtc.AddMilliseconds(600), baseUtc),
              "Unexpected stale config timestamp threshold");

        DateTime selfCreateUtc;
        Process selfProc = Process.GetCurrentProcess();
        Check(ConfigHelper.TryGetProcessCreateTimeUtc(selfProc.Id, out selfCreateUtc),
              "Failed to read current process creation time via NtQuerySystemInformation");
        double driftSec = Math.Abs((selfCreateUtc - selfProc.StartTime.ToUniversalTime()).TotalSeconds);
        Check(driftSec < 1.0, "Process creation time mismatch: drift=" + driftSec);
        Check(!ConfigHelper.TryGetProcessCreateTimeUtc(-1, out selfCreateUtc) &&
              !ConfigHelper.TryGetProcessCreateTimeUtc(int.MaxValue, out selfCreateUtc),
              "Invalid PID should not resolve creation time");

        int dummyPid;
        Check(!ConfigHelper.TryGetServiceProcessId("", out dummyPid) &&
              !ConfigHelper.TryGetServiceProcessId("XqNonExistentSvc_" + Guid.NewGuid().ToString("N"), out dummyPid),
              "Non-existent service should return false");

        // Real Session 0 system service query (proves non-admin SCM + NtQuerySystemInformation works where Process.StartTime would deny access)
        IntPtr scmProbe = NativeMethods.OpenSCManager(null, null, 0x0001);
        if (scmProbe != IntPtr.Zero)
        {
            IntPtr svcProbe = NativeMethods.OpenService(scmProbe, "RpcSs", 0x0004);
            bool canOpenRpcSs = svcProbe != IntPtr.Zero;
            if (canOpenRpcSs) NativeMethods.CloseServiceHandle(svcProbe);
            NativeMethods.CloseServiceHandle(scmProbe);
            if (canOpenRpcSs)
            {
                int rpcPid;
                DateTime rpcCreateUtc;
                Check(ConfigHelper.TryGetServiceProcessId("RpcSs", out rpcPid) && rpcPid > 0,
                      "Failed to query Session 0 RpcSs PID via QueryServiceStatusEx");
                Check(ConfigHelper.TryGetProcessCreateTimeUtc(rpcPid, out rpcCreateUtc) &&
                      rpcCreateUtc > new DateTime(2020, 1, 1, 0, 0, 0, DateTimeKind.Utc) &&
                      rpcCreateUtc <= DateTime.UtcNow.AddMinutes(2),
                      "Failed to read Session 0 RpcSs creation time without elevation");
            }
        }

        // PID reuse self-healing cache test
        ConfigHelper.InvalidateServiceCache();
        int queryCount = 0;
        DateTime simulatedStart = baseUtc;
        Func<int, DateTime> fakeQuery = delegate (int p) { queryCount++; return simulatedStart; };
        Check(!ConfigHelper.IsServiceConfigStaleForPid(888, baseUtc.AddSeconds(-5), fakeQuery) && queryCount == 1,
              "Initial cache population failed");
        Check(!ConfigHelper.IsServiceConfigStaleForPid(888, baseUtc.AddSeconds(-2), fakeQuery) && queryCount == 1,
              "Fresh timestamp should hit cache without re-querying");
        // Simulate service restart that reused the exact same PID 888 after config was modified at baseUtc+10s
        simulatedStart = baseUtc.AddSeconds(15);
        Check(!ConfigHelper.IsServiceConfigStaleForPid(888, baseUtc.AddSeconds(10), fakeQuery) && queryCount == 2,
              "PID reuse after service restart must re-query and self-heal instead of falsely reporting stale");
        // Simulate actual stale edit at baseUtc+30s while service stayed at baseUtc+15s
        Check(ConfigHelper.IsServiceConfigStaleForPid(888, baseUtc.AddSeconds(30), fakeQuery) && queryCount == 3,
              "Actual stale edit after restart must be flagged");
        ConfigHelper.InvalidateServiceCache();

        // Unexpected service stop state machine (with 1-poll transient restart debounce)
        bool latched, alert;
        Check(ConfigHelper.EvaluateUnexpectedStopState(true, false, false, 2, 1, false, out latched, out alert) &&
              !latched && !alert,
              "First unexpected stopped poll must hold tray alive while debouncing transient external restart");
        Check(ConfigHelper.EvaluateUnexpectedStopState(true, false, false, 2, 2, false, out latched, out alert) &&
              latched && alert,
              "Second consecutive stopped poll with active launchers must latch and alert once");
        Check(ConfigHelper.EvaluateUnexpectedStopState(false, false, false, 2, 3, true, out latched, out alert) &&
              latched && !alert,
              "Subsequent poll while latched must stay latched without repeating alert");
        Check(!ConfigHelper.EvaluateUnexpectedStopState(false, false, false, 0, 4, true, out latched, out alert) &&
              !latched && !alert,
              "Latch must release once all active launchers exit");
        Check(!ConfigHelper.EvaluateUnexpectedStopState(false, true, false, 2, 0, true, out latched, out alert) &&
              !latched && !alert,
              "Latch must release once service restarts");
        Check(!ConfigHelper.EvaluateUnexpectedStopState(true, false, true, 2, 2, false, out latched, out alert) &&
              !latched && !alert,
              "Expected stop (xq_wintun off / UI stop) must never hold, latch or alert");
        Check(!ConfigHelper.EvaluateUnexpectedStopState(true, false, false, 0, 2, false, out latched, out alert) &&
              !latched && !alert,
              "Unexpected stop with zero active launchers should exit quietly");
        Check(!ConfigHelper.EvaluateUnexpectedStopState(false, false, false, 1, 2, false, out latched, out alert) &&
              !latched && !alert,
              "Already-stopped service at startup must not trigger crash latch");
        // Expected-stop notice must NOT be cleared while service is still running (e.g., while user reviews xq_wintun off UAC prompt)
        Check(!ConfigHelper.ShouldClearExpectedStop(true, true),
              "ShouldClearExpectedStop must stay false when service was already running");
        Check(ConfigHelper.ShouldClearExpectedStop(false, true),
              "ShouldClearExpectedStop must return true only when service transitions from stopped to running");
        Check(!ConfigHelper.ShouldClearExpectedStop(true, false) && !ConfigHelper.ShouldClearExpectedStop(false, false),
              "ShouldClearExpectedStop must stay false while service is stopped");

        // 子进程跟踪：随机名称查不到；系统自带的会话即使无权查看也算存在
        Check(ConfigHelper.TrackingSessionName == "ProxiFyreProcessTree" &&
              ConfigHelper.IsTraceSessionMissing("xq-test-" + Guid.NewGuid().ToString("N")) &&
              !ConfigHelper.IsTraceSessionMissing("EventLog-System"),
              "ETW 会话是否存在判断错误");
        int missingPolls = 0;
        bool trackingLost = false;
        string tracking = "";
        foreach (char poll in "110111101111")
            tracking += (ConfigHelper.EvaluateTrackingState(poll == '1', ref missingPolls, ref trackingLost) ? "A" : "-") + (trackingLost ? "L" : ".");
        Check(tracking == "-.-.-.-.-.AL-L-.-.-.AL-L",
              "连续 3 次查不到会话才告警一次，恢复后重新计数: " + tracking);

        // HTTP status parsing for egress probe
        int httpStatus;
        string httpBody;
        Check(ConfigHelper.TryParseHttpResponseBody("HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nip=1.2.3.4\nloc=US\n", out httpStatus, out httpBody) &&
              httpStatus == 200 && httpBody.IndexOf("ip=1.2.3.4", StringComparison.Ordinal) >= 0,
              "Valid HTTP 200 trace must parse");
        Check(!ConfigHelper.TryParseHttpResponseBody("HTTP/1.1 502 Bad Gateway\r\n\r\nip=1.2.3.4", out httpStatus, out httpBody) &&
              httpStatus == 502,
              "HTTP 502 must be rejected even if body contains ip=");
        Check(!ConfigHelper.TryParseHttpResponseBody("HTTP/1.1 403 Forbidden\r\n\r\nAccess denied", out httpStatus, out httpBody) &&
              httpStatus == 403,
              "HTTP 403 must be rejected");
        Check(!ConfigHelper.TryParseHttpResponseBody("garbage without headers", out httpStatus, out httpBody) &&
              httpStatus == 0,
              "Malformed HTTP response without headers must be rejected");
        // ParseCloudflareTrace must reject non-IP HTML/portal pages even when HTTP 200
        string parsedIp, parsedLoc;
        ConfigHelper.ParseCloudflareTrace("<!DOCTYPE html><html><body>Login</body></html>", out parsedIp, out parsedLoc);
        Check(parsedIp == null, "ParseCloudflareTrace must reject HTML portal body");
        ConfigHelper.ParseCloudflareTrace("ip=not-an-ip\nloc=US\n", out parsedIp, out parsedLoc);
        Check(parsedIp == null, "ParseCloudflareTrace must reject invalid ip= value");
        ConfigHelper.ParseCloudflareTrace("ip=203.0.113.9\nloc=JP\n", out parsedIp, out parsedLoc);
        Check(parsedIp == "203.0.113.9" && parsedLoc == "JP", "ParseCloudflareTrace must accept valid IPv4 trace");
    }

    private static SessionProcess MakeProcess(int pid, int parent, string name, DateTime started, int session = 3)
    {
        return new SessionProcess { Pid = pid, ParentPid = parent, Name = name, StartedUtc = started, SessionId = session };
    }

    private static void CheckSessions()
    {
        DateTime start = new DateTime(2026, 12, 5, 10, 0, 0, DateTimeKind.Utc);
        var processes = new[] {
            MakeProcess(21, 0, "xq-tun-run-17002.exe", start),
            MakeProcess(22, 21, "Code.exe", start),
            MakeProcess(23, 22, "XQ-TUN-RUN-17001.EXE", start),
            MakeProcess(24, 23, "pwsh.exe", DateTime.MinValue),
            MakeProcess(25, 24, "tray.exe", start),
            MakeProcess(31, 0, "xq-tun-run-16999.exe", DateTime.MinValue),
            MakeProcess(32, 31, "tool.exe", start),
            MakeProcess(41, 0, "xq-tun-run.exe", start),
            MakeProcess(42, 41, "Code.exe", start),
            MakeProcess(43, 41, "code.EXE", start),
            MakeProcess(44, 43, "renderer.exe", start),
            MakeProcess(45, 41, "old.exe", start.AddSeconds(-1)),
            MakeProcess(46, 45, "detached.exe", start),
            MakeProcess(47, 41, "foreign.exe", start, 4),
            MakeProcess(48, 0, "xq-tun-run.exe", start, 4),
            MakeProcess(49, 48, "other.exe", start),
            MakeProcess(50, 51, "loop-a.exe", start),
            MakeProcess(51, 50, "loop-b.exe", start),
            MakeProcess(52, 0, "xq-tun-run-other.exe", start),
            MakeProcess(53, 0, "xq-tun-run-99999.exe", start)
        };
        bool inside;
        var routes = new[] { new RouteEntry { Name = "us", Port = 17001 }, new RouteEntry { Name = "sg", Port = 17002 } };
        var rows = SessionDashboard.BuildRows(processes, 3, 25, 3066, routes, start.AddHours(26), out inside);
        Check(inside && rows.Select(r => r.Pid).SequenceEqual(new[] { 41, 31, 23, 21 }), "会话排序、归属或托盘祖先判断错误");
        Check(rows[0].Label == "主出口" && rows[0].Port == 3066 && rows[0].Duration == "26:00:00" &&
              rows[0].Programs == "Code×2" && rows[0].Descendants == 3, "直接子进程合并、PID 复用或跨会话过滤错误");
        Check(rows[1].Label == ":16999" && rows[1].Programs == "tool" && rows[1].Duration == "—", "未知端口或时间处理错误");
        Check(rows[2].Label == "us" && rows[2].Programs == "pwsh" && rows[2].Descendants == 2 &&
              rows[3].Label == "sg" && rows[3].Programs == "Code" && rows[3].Descendants == 1, "嵌套启动壳重复计数");
        SessionDashboard.BuildRows(processes, 3, 46, 3066, routes, start, out inside);
        Check(!inside, "PID 复用导致误报托盘处于会话中");
        Check(SessionDashboard.BuildRows(processes, 9, 25, 3066, routes, start, out inside).Count == 0 && !inside,
              "空会话应返回空列表");
        var tree = SessionDashboard.BuildProcessTree(processes, 41, 3);
        Check(tree.Count == 4 && tree[0].Pid == 41 && tree.Any(n => n.Pid == 48) == false &&
              tree.Any(n => n.Pid == 42 && n.Depth == 1) && tree.Any(n => n.Pid == 44 && n.Depth == 2),
              "进程树未按会话、PID 重用和循环规则构建");
        var verifyResults = new List<VerifyReport.TargetResult> {
            new VerifyReport.TargetResult { Name = "MAIN", Port = 3066, Country = "US", Result = "PASS" },
            new VerifyReport.TargetResult { Name = "US", Port = 17001, Country = "SG", Result = "WARN" },
            new VerifyReport.TargetResult { Name = "unknown", Port = 19999, Result = "FAIL" }
        };
        var mapped = RouteVerifyMapper.Map(routes, verifyResults);
        Check(mapped[0].Status == "WARN" && mapped[0].Country == "SG" && mapped[1].Status == "—",
              "路由自检结果未按名称或端口映射");
        var byPort = RouteVerifyMapper.Map(routes, new[] {
            new VerifyReport.TargetResult { Name = "端口结果", Port = 17002, Result = "PASS" }
        });
        Check(byPort[1].Status == "PASS", "路由自检结果未按端口映射");
        var recheck = new List<VerifyReport.TargetResult> {
            new VerifyReport.TargetResult { Name = "us", Port = 17001, Result = "PASS" }
        };
        RouteVerifyMapper.RemoveTarget(recheck, "US", 17001);
        Check(recheck.Count == 0, "复查开始时未清除旧槽位结果");
        RouteVerifyMapper.UpsertTarget(recheck, new VerifyReport.TargetResult { Name = "us", Port = 17001, Result = "FAIL" });
        Check(recheck.Count == 1 && recheck[0].Result == "FAIL", "复查结果未写回槽位");
        Check(RouteVerifyMapper.BuildSummary(verifyResults, new DateTime(2026, 1, 1, 18, 40, 0)) ==
              "上次自检 18:40 · 主出口 PASS（US） · 槽位 PASS 0 / WARN 1 / FAIL 1", "路由自检摘要统计错误");
    }

    private static void CheckVerifyOutput()
    {
        string json = "{\"version\":1,\"service\":\"Running\",\"inSession\":false,\"targets\":[" +
            "{\"name\":\"main\",\"port\":3066,\"region\":\"\",\"upstreamIp\":\"203.0.113.42\",\"country\":\"US\"," +
            "\"tunIp\":\"203.0.113.42\",\"result\":\"PASS\",\"note\":\"\"}," +
            "{\"name\":\"\\u6d4b\\u8bd5\",\"port\":17006,\"region\":\"UK\",\"country\":\"GB\",\"result\":\"FAIL\"," +
            "\"tunIp\":\"192.0.2.73\",\"note\":\"不同 192.0.2.73\"}]}";
        var report = VerifyReport.Parse("{\"error\":\"旧结果\"}\r\n提示\n" + json + "\r\n无关文本", "");
        Check(report.Error == null && report.Rows.Count == 2 && report.Rows[0][0] == "主出口" &&
              report.Rows[0][1] == "3066" && report.Rows[0][3].Contains("203.0.*.*") &&
              report.Rows[0][3].Contains(ConfigHelper.FormatCountryLabel("US")) &&
              report.Rows[1][0] == "测试" && report.Rows[1][2] == "UK" && report.Rows[1][4] == "192.0.*.*" &&
              report.Rows[1][5] == "FAIL", "自检表格字段或非 ASCII 文本解析失败");
        string copied = report.CopyText();
        Check(copied.Contains("主出口\t3066") && !copied.Contains("203.0.113.42") && !copied.Contains("192.0.2.73"),
              "复制结果泄露完整 IP");
        Check(VerifyReport.Parse("{\"version\":1,\"error\":\"目标不存在\"}", "").Error == "目标不存在", "未展示脚本错误");
        string ipv6Json = "{\"version\":2,\"targets\":[{\"name\":\"main\",\"port\":3066,\"upstreamIp\":\"2001:0db8:0:0:0:0:0:1\",\"tunIp\":\"2001:db8::1\",\"result\":\"PASS\",\"note\":\"出口 2001:db8::1\"}]}";
        var ipv6 = VerifyReport.Parse(ipv6Json, "");
        Check(ipv6.Error == null && ipv6.Rows[0][3] == "2001:db8:*" && ipv6.Rows[0][4] == "2001:db8:*" &&
              ipv6.Rows[0][6] == "出口 2001:db8:*" && ipv6.CopyText().Contains("2001:db8:*") && !ipv6.CopyText().Contains("2001:0db8"),
              "IPv6 自检出口未正确脱敏");
        Check(VerifyReport.Parse("{\"version\":2,\"targets\":[]}", "").Error != null, "空的 v2 自检结果未被拒绝");
        Check(VerifyReport.Parse("{\"version\":3,\"targets\":[{\"name\":\"main\",\"result\":\"PASS\"}]}", "").Error != null,
              "错误的自检版本未被拒绝");
        Check(VerifyReport.Mask("时间 18:28:52，出口 2001:0db8::1") == "时间 18:28:52，出口 2001:db8:*",
              "IPv6 脱敏错误地改动时间文本");
        string error = VerifyReport.Parse("garbage\n{broken}", "开头" + new string('x', 500) + "结尾 192.0.2.73").Error;
        Check(error.Contains("结尾 192.0.*.*") && !error.Contains("开头"), "未展示已脱敏的标准错误末尾");
        string ipv6Error = VerifyReport.Parse("garbage", "错误 2001:0db8::2").Error;
        Check(ipv6Error.Contains("2001:db8:*") && !ipv6Error.Contains("2001:0db8::2"), "未脱敏 stderr 中的 IPv6");
    }

    // 跟踪状态要反映到菜单、图标、悬停文字和窗口卡片，托盘重启服务后重新判断。
    // 跳过构造函数，不在桌面上显示托盘图标，也不启动轮询。
    private static void CheckTrackingWiring()
    {
        var ctx = (TrayApplicationContext)FormatterServices.GetUninitializedObject(typeof(TrayApplicationContext));
        GC.SuppressFinalize(ctx);
        MethodInfo statusText = typeof(TrayApplicationContext).GetMethod("GetStatusText", BindingFlags.Instance | BindingFlags.NonPublic);
        using (var icon = new NotifyIcon())
        using (var form = new ConfigForm(ctx))
        {
            SetPrivate(ctx, "_tray", icon);
            SetPrivate(ctx, "_configForm", form);
            SetPrivate(ctx, "_lastEndpoint", "127.0.0.1:3066");
            foreach (bool lost in new[] { true, false })
            {
                SetPrivate(ctx, "_trackingLost", lost);
                form.UpdateServiceStatusBanner(true, "127.0.0.1:3066", false);
                Check(((string)statusText.Invoke(ctx, new object[] { true })).Contains("跟踪已中断") == lost &&
                      (bool)GetPrivate(form, "_trackingLost") == lost, "菜单或窗口卡片没有反映跟踪状态: " + lost);
            }

            bool running = Program.IsServiceRunning();
            foreach (bool restarted in new[] { false, true })
            {
                SetPrivate(ctx, "_missingTrackingPolls", 3);
                SetPrivate(ctx, "_trackingLost", true);
                SetPrivate(ctx, "_trayIconActive", true);
                InvokePrivate(ctx, "BeginServiceOperation");
                // 取消 UAC 时服务进程不变，原来的结论保留
                if (restarted) SetPrivate(ctx, "_pidBeforeServiceOp", -1);
                InvokePrivate(ctx, "EndServiceOperation", true);
                if (!running) continue;
                Check((bool)GetPrivate(ctx, "_trackingLost") != restarted && (int)GetPrivate(ctx, "_missingTrackingPolls") == (restarted ? 0 : 3),
                      "服务操作结束后的跟踪状态不正确: 已重启=" + restarted);
                if (!restarted)
                    Check(!(bool)GetPrivate(ctx, "_trayIconActive") && icon.Text.Contains("跟踪已中断"), "图标或悬停文字没有反映跟踪中断");
            }

            // 预置为中断，轮询一次后按真实会话重新判断
            SetPrivate(ctx, "_missingTrackingPolls", 3);
            SetPrivate(ctx, "_trackingLost", true);
            InvokePrivate(ctx, "OnPollTick", null, EventArgs.Empty);
            Check((bool)GetPrivate(ctx, "_trackingLost") == (running && ConfigHelper.IsTraceSessionMissing(ConfigHelper.TrackingSessionName)),
                  "轮询没有检查子进程跟踪");
        }
        Console.WriteLine("PASS 托盘菜单和窗口卡片反映子进程跟踪状态");
        Console.WriteLine(Program.IsServiceRunning()
            ? "PASS 托盘图标和悬停文字反映子进程跟踪状态，重启服务后重新判断"
            : "SKIP 托盘图标、悬停文字和重启后的跟踪状态（ProxiFyreService 未运行）");
    }

    private static void SetPrivate(object instance, string name, object value)
    {
        instance.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic).SetValue(instance, value);
    }

    private static object GetPrivate(object instance, string name)
    {
        FieldInfo field = instance.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic);
        if (field == null) throw new Exception("Missing private field " + name);
        return field.GetValue(instance);
    }

    private static void InvokePrivate(object instance, string name, params object[] args)
    {
        MethodInfo method = instance.GetType().GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic);
        if (method == null) throw new Exception("Missing private method " + name);
        method.Invoke(instance, args);
    }

    private static bool IsInside(System.Windows.Forms.Control child, System.Windows.Forms.Control parent)
    {
        System.Drawing.Point p = child.Location;
        System.Windows.Forms.Control current = child.Parent;
        while (current != null && current != parent)
        {
            p.Offset(current.Left, current.Top);
            current = current.Parent;
        }
        return current == parent && p.X >= 0 && p.Y >= 0 &&
            p.X + child.Width <= parent.ClientSize.Width && p.Y + child.Height <= parent.ClientSize.Height;
    }

    private static int CountFullyVisibleRows(System.Windows.Forms.ListView list)
    {
        int count = 0;
        for (int i = 0; i < list.Items.Count; i++)
        {
            System.Drawing.Rectangle rect = list.GetItemRect(i);
            if (rect.Top >= 0 && rect.Bottom <= list.ClientSize.Height) count++;
        }
        return count;
    }

    private static void CheckRouteColumnFits(System.Windows.Forms.ListView list, int index, string[] samples)
    {
        int padding = GdiHelper.Scale(list, 16);
        int required = TextRenderer.MeasureText(list.Columns[index].Text, list.Font,
            new System.Drawing.Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width + padding;
        foreach (string sample in samples)
            required = Math.Max(required, TextRenderer.MeasureText(sample, list.Font,
                new System.Drawing.Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width + padding);
        Check(list.Columns[index].Width >= required, "路由列宽不足 " + list.Columns[index].Text + " actual=" + list.Columns[index].Width + " required=" + required);
    }

    private static string BuildLayoutVerifyJson()
    {
        var targets = new List<Dictionary<string, object>>();
        targets.Add(new Dictionary<string, object> {
            { "name", "main" }, { "port", 3066 }, { "result", "PASS" }, { "upstreamIp", "2001:db8::1" },
            { "tunIp", "2001:0db8:0:0:0:0:0:1" }, { "country", "US" }, { "endToEnd", "PASS" },
            { "countryCheck", "SKIP" }, { "note", "主出口" }
        });
        string[] names = { "us", "sg", "jp", "hk", "de", "uk", "kr", "v2rayn" };
        string[] results = { "PASS", "WARN", "FAIL", "PASS", "WARN", "FAIL", "PASS", "WARN" };
        for (int i = 0; i < names.Length; i++)
            targets.Add(new Dictionary<string, object> {
                { "name", names[i] }, { "port", i == 7 ? 16880 : 17001 + i }, { "result", results[i] },
                { "upstreamIp", i % 2 == 0 ? "203.0.113.42" : "2001:db8::42" },
                { "tunIp", i % 2 == 0 ? "203.0.113.42" : "2001:0db8:0:0:0:0:0:42" },
                { "country", i % 2 == 0 ? "US" : "GB" }, { "endToEnd", results[i] == "WARN" ? "SKIP" : results[i] },
                { "countryCheck", results[i] == "FAIL" ? "FAIL" : "PASS" }, { "note", "节点说明" }
            });
        return new JavaScriptSerializer().Serialize(new Dictionary<string, object> {
            { "version", 2 }, { "service", "Running" }, { "inSession", true }, { "targets", targets }
        });
    }

    private static void CheckConfigFormLayout()
    {
        string oldRoutes = Environment.GetEnvironmentVariable("XQ_WINTUN_ROUTES_FILE");
        string oldEndpoint = Environment.GetEnvironmentVariable("XQ_WINTUN_MIHOMO_ENDPOINT");
        Exception failure = null;
        Thread sta = new Thread(new ThreadStart(delegate
        {
            try
            {
                Environment.SetEnvironmentVariable("XQ_WINTUN_ROUTES_FILE", Path.Combine(Path.GetTempPath(), "xq-missing-" + Guid.NewGuid().ToString("N") + ".json"));
                Environment.SetEnvironmentVariable("XQ_WINTUN_MIHOMO_ENDPOINT", "http://127.0.0.1:9");
                using (var form = new ConfigForm(null))
                {
                    form.CreateControl();
                    float dpi = GdiHelper.GetDpiScale(form);
                    Check(Math.Abs(form.Width - (int)Math.Round(1060 * dpi)) <= 1 &&
                        Math.Abs(form.Height - (int)Math.Round(680 * dpi)) <= 1,
                        "ConfigForm 默认尺寸错误 " + form.Size);
                    FieldInfo loaded = form.GetType().GetField("_routesLoadedOnce", BindingFlags.Instance | BindingFlags.NonPublic);
                    loaded.SetValue(form, true);
                    var cfgField = form.GetType().GetField("_routesConfig", BindingFlags.Instance | BindingFlags.NonPublic);
                    cfgField.SetValue(form, MihomoApiClient.GetDefaultRoutesConfig());
                    InvokePrivate(form, "RenderRoutesList", "", Program.GetLauncherPath());
                    VerifyReport report = VerifyReport.Parse(BuildLayoutVerifyJson(), "");
                    InvokePrivate(form, "ApplyVerifyReportToUi", report, null, false);
                    for (int page = 0; page <= 5; page++) InvokePrivate(form, "SelectPage", page);

                    var routesPage = (System.Windows.Forms.Control)GetPrivate(form, "_routesPage");
                    var header = (System.Windows.Forms.Control)GetPrivate(form, "_routesHeaderCard");
                    var list = (System.Windows.Forms.ListView)GetPrivate(form, "_routeListView");
                    var actions = (System.Windows.Forms.Control)GetPrivate(form, "_routesActionCard");
                    var summary = (System.Windows.Forms.Label)GetPrivate(form, "_verifySummary");
                    var warning = (System.Windows.Forms.Label)GetPrivate(form, "_trayWarning");
                    var tree = (System.Windows.Forms.TextBox)GetPrivate(form, "_sessionTree");
                    var buttons = new[] { "_routeRefreshBtn", "_routeSubRefreshBtn", "_routePingAllBtn", "_verifyBtn", "_copyVerifyBtn", "_routeSyncPfBtn" }
                        .Select(n => (System.Windows.Forms.Control)GetPrivate(form, n)).ToArray();
                    var rhGrid = (System.Windows.Forms.Control)((System.Windows.Forms.Control)GetPrivate(form, "_routesHeaderCard")).Controls[0];
                    InvokePrivate(form, "SelectPage", 4);
                    Check(ModernListView.GetResultColor(UiTheme.CreateLight(), "—") == UiTheme.CreateLight().TextSecondary &&
                        ModernListView.GetResultColor(UiTheme.CreateLight(), "-") == UiTheme.CreateLight().TextSecondary,
                        "自检占位符颜色错误");
                    foreach (System.Drawing.Size size in new[] { new System.Drawing.Size(1060, 680), new System.Drawing.Size(780, 600) })
                    {
                        form.Size = size;
                        foreach (bool longText in new[] { false, true })
                        {
                            var sync = (FluentButton)GetPrivate(form, "_routeSyncPfBtn");
                            sync.Text = longText ? "同步槽位到 ProxiFyre (需 UAC)" : "槽位已同步 (可重检)";
                            sync.UpdatePreferredWidth();
                            foreach (bool showWarning in new[] { false, true })
                            {
                                warning.Visible = showWarning;
                                form.GetType().GetField("_showTrayWarning", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(form, showWarning);
                                InvokePrivate(form, "UpdateRoutesHeaderLayout");
                                form.PerformLayout();
                                routesPage.PerformLayout();
                                InvokePrivate(form, "UpdateRoutesHeaderLayout");
                                form.PerformLayout();
                                Check(IsInside(summary, header), "自检摘要不在 header 内");
                                if (showWarning) Check(IsInside(warning, header), "托盘警告不在 header 内 w=" + warning.Bounds + " h=" + header.ClientRectangle + " p=" + warning.Parent.Bounds);
                                int lastBottom = rhGrid.Top + rhGrid.Controls.Cast<System.Windows.Forms.Control>()
                                    .Where(c => c.Height > 0).Select(c => c.Bottom).DefaultIfEmpty(0).Max();
                                Check(header.ClientSize.Height - lastBottom <= header.Padding.Bottom + GdiHelper.Scale(header, 4), "路由页 header 内容后有空白带 card=" + header.ClientSize.Height + " last=" + lastBottom + " pad=" + header.Padding.Bottom);
                                foreach (var button in buttons) Check(IsInside(button, header), "路由页按钮被 header 裁剪");
                                Check(summary.Height >= summary.Font.Height, "自检摘要被裁剪 " + size);
                                CheckRouteColumnFits(list, 0, new[] { "v2rayn" });
                                CheckRouteColumnFits(list, 1, new[] { "17001" });
                                CheckRouteColumnFits(list, 2, new[] { "新加坡出口", "混合端口" });
                                CheckRouteColumnFits(list, 4, new[] { "1234ms" });
                                CheckRouteColumnFits(list, 5, new[] { "UK" });
                                CheckRouteColumnFits(list, 6, new[] { "OK", "未同步" });
                                CheckRouteColumnFits(list, 7, new[] { "GB", "—" });
                                CheckRouteColumnFits(list, 8, new[] { "PASS", "WARN", "FAIL", "SKIP", "复查中" });
                                int fixedColumns = Enumerable.Range(0, 9).Sum(i => list.Columns[i].Width);
                                int clientWidth = list.ClientSize.Width;
                                int scrollSlack = SystemInformation.VerticalScrollBarWidth + GdiHelper.Scale(list, 4);
                                int minimumNode = GdiHelper.Scale(list, 110);
                                Check(list.Columns[3].Width >= minimumNode, "节点列低于最小宽度");
                                if (size.Width >= 1000) Check(fixedColumns <= clientWidth + scrollSlack,
                                    "默认窗口路由列产生横向滚动 total=" + fixedColumns + " client=" + clientWidth);
                                if (size.Width >= 1000)
                                {
                                    Check(fixedColumns >= clientWidth - scrollSlack,
                                        "默认窗口节点列未填满剩余宽度 total=" + fixedColumns + " client=" + clientWidth);
                                    Check(list.Columns[3].Width > minimumNode + GdiHelper.Scale(list, 4),
                                        "默认窗口节点列未超过最小宽度 actual=" + list.Columns[3].Width + " minimum=" + minimumNode);
                                }
                                else Check(list.Columns[3].Width <= minimumNode + GdiHelper.Scale(list, 4), "最小窗口节点列未收缩");
                                int visibleRows = CountFullyVisibleRows(list);
                                int expected = size.Width >= 1000 ? (showWarning ? 5 : 6) : (longText ? (showWarning ? 2 : 3) : (showWarning ? 3 : 4));
                                Console.WriteLine("PASS 路由布局 {0} text={1} warning={2} rows={3}", size, longText ? "long" : "short", showWarning, visibleRows);
                                Check(visibleRows >= expected, "路由可见行数不足 " + size + " actual=" + visibleRows + " expected=" + expected);
                                Check(actions.Bounds.Bottom <= routesPage.ClientSize.Height && actions.Height > 0, "节点切换卡片不可见");
                            }
                        }
                    }
                    var syncResize = (FluentButton)GetPrivate(form, "_routeSyncPfBtn");
                    syncResize.Text = "同步槽位到 ProxiFyre (需 UAC)";
                    syncResize.UpdatePreferredWidth();
                    form.GetType().GetField("_showTrayWarning", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(form, false);
                    warning.Visible = false;
                    form.Size = new System.Drawing.Size(1060, 680);
                    InvokePrivate(form, "UpdateRoutesHeaderLayout");
                    form.PerformLayout();
                    form.Size = new System.Drawing.Size(780, 600);
                    form.PerformLayout();
                    foreach (var button in buttons) Check(IsInside(button, header), "缩小窗口后 header 控件溢出");
                    Check(IsInside(summary, header), "缩小窗口后摘要溢出");
                    int resizeLast = rhGrid.Top + rhGrid.Controls.Cast<System.Windows.Forms.Control>().Where(c => c.Height > 0).Select(c => c.Bottom).DefaultIfEmpty(0).Max();
                    Check(header.ClientSize.Height - resizeLast <= header.Padding.Bottom + GdiHelper.Scale(header, 4), "缩小窗口后 header 空白带");
                    form.Size = new System.Drawing.Size(1060, 680);
                    form.PerformLayout();
                    foreach (var button in buttons) Check(IsInside(button, header), "放大窗口后 header 控件溢出");
                    Check(IsInside(summary, header), "放大窗口后摘要溢出");
                    Console.WriteLine("PASS 路由 resize 1060→780→1060");
                    var sessionsPage = (System.Windows.Forms.Control)GetPrivate(form, "_sessionsPage");
                    foreach (System.Drawing.Size sessionSize in new[] { new System.Drawing.Size(1060, 680), new System.Drawing.Size(780, 600) })
                    {
                        form.Size = sessionSize;
                        InvokePrivate(form, "SelectPage", 5);
                        form.PerformLayout();
                        Check(IsInside(tree, sessionsPage) && tree.Height >= 150, "会话进程树区域塌缩 " + sessionSize);
                        InvokePrivate(form, "SelectPage", 4);
                    }
                    ((System.Windows.Forms.Timer)GetPrivate(form, "_sessionTimer")).Stop();
                    for (int wait = 0; wait < 100 && (bool)GetPrivate(form, "_sessionBusy"); wait++) Thread.Sleep(20);
                    InvokePrivate(form, "SelectPage", 4);
                }
                Console.WriteLine("PASS ConfigForm layout constructed");
                CheckTrackingWiring();
            }
            catch (Exception ex) { failure = ex; }
        }));
        sta.SetApartmentState(ApartmentState.STA);
        sta.Start();
        sta.Join();
        Environment.SetEnvironmentVariable("XQ_WINTUN_ROUTES_FILE", oldRoutes);
        Environment.SetEnvironmentVariable("XQ_WINTUN_MIHOMO_ENDPOINT", oldEndpoint);
        if (failure != null) throw new Exception("ConfigForm layout test failed", failure);
    }

    private static void CheckVerifyLaunch(string pwsh, string stub)
    {
        File.WriteAllText(stub, "# xq_wintun-tray-api: 4\nthrow '不应执行旧脚本'");
        Check(VerifyReport.Run(pwsh, stub).Error.Contains("版本不匹配"), "自检应拒绝旧版脚本");
        Check(VerifyReport.Run(null, stub).Error.Contains("PowerShell") &&
              VerifyReport.Run(pwsh, stub + ".missing").Error.Contains("控制脚本"), "未正确报告缺失的脚本或程序");
        File.WriteAllText(stub, "# xq_wintun-tray-api: 5\nfunction xq_wintun {\n" +
            "if (($args -join ' ') -ne 'route verify -Json' -or $env:TZ -or " +
            "(Get-ChildItem Env:XQ_WINTUN_* | Where-Object Name -notin 'XQ_WINTUN_ROUTES_FILE','XQ_WINTUN_MIHOMO_TEST') -or " +
            "$env:XQ_WINTUN_ROUTES_FILE -cne 'test' -or $env:XQ_WINTUN_MIHOMO_TEST -cne 'test') " +
            "{ throw '自检参数或环境错误' }\n" +
            "'{\"version\":1,\"targets\":[{\"name\":\"main\",\"port\":3066,\"result\":\"FAIL\"}]}'\nexit 1\n}");
        var names = new[] { "XQ_WINTUN_ACTIVE", "XQ_WINTUN_REGION", "XQ_WINTUN_ROUTE", "XQ_WINTUN_PORT",
                            "XQ_WINTUN_ROOT_PID", "XQ_WINTUN_ROUTES_FILE", "XQ_WINTUN_MIHOMO_TEST", "TZ" };
        string[] saved = names.Select(k => Environment.GetEnvironmentVariable(k)).ToArray();
        try
        {
            foreach (string k in names) Environment.SetEnvironmentVariable(k, "test");
            var psi = Program.BuildVerifyStartInfo(pwsh, stub);
            Check(!psi.UseShellExecute && psi.CreateNoWindow && psi.RedirectStandardError && psi.RedirectStandardOutput &&
                  psi.Arguments.StartsWith("-NoLogo -NoProfile -NonInteractive -Command "), "自检启动参数不完整");
            VerifyReport report = VerifyReport.Run(pwsh, stub);
            Check(report.Error == null && report.Rows.Count == 1 && report.Rows[0][5] == "FAIL",
                  "自检命令行、环境清理或非零退出码解析失败。" + report.Error);
        }
        finally
        {
            for (int i = 0; i < names.Length; i++) Environment.SetEnvironmentVariable(names[i], saved[i]);
        }
    }

    // Run the exact command line the tray builds against a stub control script.
    private static void CheckShellLaunch(string realScript)
    {
        bool rejected = false;
        try { Program.BuildShellArguments("x.ps1", "ZZ"); } catch (ArgumentException) { rejected = true; }
        Check(rejected, "Unsupported region accepted");
        bool badRouteRejected = false;
        try { Program.BuildShellArguments("x.ps1", "", "us; calc"); } catch (ArgumentException) { badRouteRejected = true; }
        Check(badRouteRejected, "Unsafe route name accepted");
        Check(Program.BuildShellArguments("x.ps1", null) == Program.BuildShellArguments("x.ps1", ""),
              "Null region should be treated identically to empty default region");
        Check(Program.BuildShellArguments("x.ps1", "", "us").IndexOf("xq_wintun shell -Route us", StringComparison.Ordinal) >= 0,
              "Route argument missing from shell command line");
        Check(Program.IsControlScriptCompatible(realScript), "Repository xq_wintun.ps1 lacks " + Program.TrayApiMarker);
        Check(Program.TrayApiMarker == "# xq_wintun-tray-api: 5" &&
              File.ReadAllLines(realScript).Contains("# xq_wintun-tray-api: 4"), "仓库脚本应同时支持新旧托盘");

        string pwsh = Program.FindPwsh();
        Check(pwsh != null, "pwsh.exe not found");
        // PowerShell treats ' \u2018 \u2019 \u201a \u201b as single quotes; the path must survive all of them.
        string dir = Path.Combine(Path.GetTempPath(),
            "xq tray 'a' O\u2019Brien \u2018b\u2019 \u201ac\u201b " + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        try
        {
            string stub = Path.Combine(dir, "xq_wintun.ps1");
            File.WriteAllText(stub,
                "function Read-Host { Write-Host 'WAIT' }; " +
                "function xq_wintun { if ($args -contains 'blocked') { Write-Host 'REJECT'; return }; " +
                "$script:XqTrayShellCompleted = $true; 'ARGS|' + ($args -join ' ') + '|' + $env:XQ_WINTUN_ACTIVE + '|' + $env:XQ_WINTUN_REGION + '|' + $env:XQ_WINTUN_ROUTE + '|' + $env:XQ_WINTUN_PORT + '|' + $env:TZ }");
            Check(!Program.IsControlScriptCompatible(stub), "Script without the tray marker accepted");
            // From a regional session: session markers, route and region variables must not leak.
            Check(RunShell(pwsh, stub, "US", "", true) == "ARGS|shell -US|||||", "US launch from a regional session");
            Check(RunShell(pwsh, stub, "SG", "", true) == "ARGS|shell -SG|||||", "SG launch from a regional session");
            Check(RunShell(pwsh, stub, "JP", "", true) == "ARGS|shell -JP|||||", "JP launch from a regional session");
            Check(RunShell(pwsh, stub, "UK", "", true) == "ARGS|shell -UK|||||", "UK launch from a regional session");
            Check(RunShell(pwsh, stub, "", "us", true) == "ARGS|shell -Route us|||||", "Route launch from a regional session");
            Check(RunShell(pwsh, stub, "", "blocked", true).Replace("\r", "") == "REJECT\nWAIT",
                  "Rejected route should keep the error visible until acknowledgement");
            bool badRegionRejected = false;
            try { Program.BuildShellArguments(stub, "XX", ""); } catch (ArgumentException) { badRegionRejected = true; }
            Check(badRegionRejected, "Unsupported region XX should be rejected");
            // Default launch from a plain tray keeps the inherited timezone (both "" and null region).
            Check(RunShell(pwsh, stub, "", "", false) == "ARGS|shell|||||UTC", "Default launch keeps inherited TZ");
            Check(RunShell(pwsh, stub, null, null, false) == "ARGS|shell|||||UTC", "Null-region default launch keeps inherited TZ");
            CheckVerifyLaunch(pwsh, stub);
        }
        finally
        {
            Directory.Delete(dir, true);
        }
    }

    private static string RunShell(string pwsh, string stub, string region, string routeName, bool fromRegionalSession)
    {
        var psi = new ProcessStartInfo(pwsh, Program.BuildShellArguments(stub, region, routeName));
        psi.UseShellExecute = false;
        psi.RedirectStandardOutput = true;
        psi.EnvironmentVariables["XQ_WINTUN_ACTIVE"] = "1";
        psi.EnvironmentVariables["XQ_WINTUN_ROOT_PID"] = "1234";
        psi.EnvironmentVariables["XQ_WINTUN_ROUTE"] = "old-route";
        psi.EnvironmentVariables["XQ_WINTUN_PORT"] = "17001";
        psi.EnvironmentVariables["TZ"] = fromRegionalSession ? "PST8PDT" : "UTC";
        if (fromRegionalSession) psi.EnvironmentVariables["XQ_WINTUN_REGION"] = "US";
        else psi.EnvironmentVariables.Remove("XQ_WINTUN_REGION");
        Program.PrepareShellEnvironment(psi.EnvironmentVariables);
        using (Process p = Process.Start(psi))
        {
            // Read asynchronously so a hung pwsh cannot block before the timeout applies.
            Task<string> output = p.StandardOutput.ReadToEndAsync();
            if (!p.WaitForExit(30000))
            {
                try { p.Kill(); } catch { }
                throw new Exception("pwsh timed out for region '" + region + "'");
            }
            string text = output.Result.Trim();
            Check(p.ExitCode == 0, "pwsh failed for region '" + region + "': " + text);
            return text;
        }
    }

    private sealed class ForcedBlackholeProxy : IWebProxy
    {
        public ICredentials Credentials { get; set; }
        public Uri GetProxy(Uri destination) { return new Uri("http://127.0.0.1:1"); }
        public bool IsBypassed(Uri host) { return false; }
    }

    private static void CheckMultiRouteAndMihomoClient(JavaScriptSerializer serializer)
    {
        Check(MihomoApiClient.IsValidRouteName("us") && MihomoApiClient.IsValidRouteName("claude-us_1.2") &&
              !MihomoApiClient.IsValidRouteName("") && !MihomoApiClient.IsValidRouteName("-bad") &&
              !MihomoApiClient.IsValidRouteName("us;calc"), "Route name validation failed");

        string tmpDir = Path.Combine(Path.GetTempPath(), "xq-tray-route-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tmpDir);
        try
        {
            string routesPath = Path.Combine(tmpDir, "routes.json");
            RoutesConfig defCfg = MihomoApiClient.LoadRoutesConfig(routesPath);
            Check(defCfg.Routes.Count == 8 && defCfg.Routes[0].Name == "us" && defCfg.Routes[0].Port == 17001 && defCfg.Routes[0].Group == "美国出口" &&
                  defCfg.Routes[2].Region == "JP" && defCfg.Routes[5].Region == "UK" && defCfg.Routes[6].Region == "KR",
                  "Unexpected default routes config");
            defCfg.Routes[0].Name = "my-us";
            defCfg.Routes[0].Region = "DE";
            defCfg.DefaultRoute = "my-us";
            MihomoApiClient.SaveRoutesConfig(defCfg, routesPath);
            RoutesConfig loaded = MihomoApiClient.LoadRoutesConfig(routesPath);
            Check(loaded.Routes[0].Name == "my-us" && loaded.Routes[0].Region == "DE" && loaded.Routes[2].Region == "JP" && loaded.DefaultRoute == "my-us",
                  "routes.json round-trip failed");

            File.WriteAllText(routesPath, "{\"controller\":{\"httpUrl\":\"http://127.0.0.1:9097\"},\"defaultRoute\":\"us\"}", Encoding.UTF8);
            string controllerError;
            RoutesConfig controllerOnly;
            Check(MihomoApiClient.TryLoadRoutesConfig(routesPath, out controllerOnly, out controllerError) &&
                  controllerOnly.HttpUrl == "http://127.0.0.1:9097" && controllerOnly.DefaultRoute == "us" && controllerOnly.Routes.Count == defCfg.Routes.Count,
                  "controller-only routes.json should keep its controller and use default slots");

            // TryLoadRoutesConfig strict structural validation (never silently swallow corrupt/invalid structure)
            string[] badRouteDocs = new[] {
                "{ broken json",
                "[1, 2, 3]",
                "{\"version\":1}",
                "{\"controller\":{},\"routes\":[]}",
                "{\"controller\":{},\"route\":[]}",
                "{\"version\":1,\"routes\":[]}",
                "{\"version\":1,\"routes\":[{\"name\":\"us\",\"port\":17001},{\"name\":\"US\",\"port\":17002}]}",
                "{\"version\":1,\"routes\":[{\"name\":\"us\",\"port\":17001},{\"name\":\"sg\",\"port\":17001}]}",
                "{\"version\":1,\"routes\":[{\"name\":\"bad;name\",\"port\":17001}]}",
                "{\"version\":1,\"routes\":[{\"name\":\"us\",\"port\":99999}]}"
            };
            for (int bi = 0; bi < badRouteDocs.Length; bi++)
            {
                string badPath = Path.Combine(tmpDir, "bad-routes-" + bi + ".json");
                File.WriteAllText(badPath, badRouteDocs[bi], Encoding.UTF8);
                RoutesConfig badCfg;
                string badErr;
                Check(!MihomoApiClient.TryLoadRoutesConfig(badPath, out badCfg, out badErr) && !string.IsNullOrEmpty(badErr),
                      "TryLoadRoutesConfig must reject malformed/invalid routes.json case " + bi);
            }

            // Run the generated PowerShell 7 payload without UAC, using fake service commands.
            CheckElevatedHashPinnedWriteScript(tmpDir);

            // Slot merge & launcher sync
            string baseExe = Path.Combine(tmpDir, "xq-tun-run.exe");
            File.WriteAllText(baseExe, "fake-exe-content");
            string copyErr;
            Check(ConfigHelper.SyncRouteLaunchers(loaded, baseExe, out copyErr), "SyncRouteLaunchers failed: " + copyErr);
            Check(File.Exists(ConfigHelper.GetRouteLauncherPath(17001, baseExe)) &&
                  File.Exists(ConfigHelper.GetRouteLauncherPath(16880, baseExe)),
                  "Slot launcher copies not created");

            var baseRule = new {
                id = "karing-local", enabled = true, includeChildren = true, appNames = new[] { baseExe, "ms-teams.exe" },
                socks5ProxyEndpoint = "127.0.0.1:3066", supportedProtocols = new[] { "TCP", "UDP" }, supportedAddressFamilies = new[] { "IPv4" }
            };
            string baseJson = serializer.Serialize(new { bypassLan = true, proxies = new[] { baseRule }, excludes = new[] { "karing.exe" } });
            string merged, mergeErr;
            bool changed;
            Check(ConfigHelper.TryMergeRouteSlots(baseJson, loaded, baseExe, out merged, out changed, out mergeErr) && changed,
                  "TryMergeRouteSlots failed: " + mergeErr);
            var mergedRoot = serializer.Deserialize<Dictionary<string, object>>(merged);
            Check(((System.Collections.IList)mergedRoot["excludes"]).Contains("verge-mihomo-alpha.exe"),
                  "Slot sync did not add the Clash Verge Alpha exclusion");
            string mergedAgain;
            bool changedAgain;
            Check(ConfigHelper.TryMergeRouteSlots(merged, loaded, baseExe, out mergedAgain, out changedAgain, out mergeErr) && !changedAgain,
                  "TryMergeRouteSlots must be idempotent");
            string ep, slotPath;
            Check(!ConfigHelper.TryFindDedicatedRouteSlot(baseJson, 3066, baseExe, out ep, out slotPath),
                  "Primary rule alone must not be reported as a dedicated synced route slot");
            Check(ConfigHelper.TryFindRouteLauncher(merged, 17001, baseExe, out ep, out slotPath) && ep == "127.0.0.1:17001",
                  "TryFindRouteLauncher failed to locate merged 17001 slot");

            // YAML scalar & controller parsing edge cases (empty secret newline, escaped pipe, null secret, 0.0.0.0:port)
            string cvYamlDir = Path.Combine(tmpDir, "cv-yaml");
            Directory.CreateDirectory(cvYamlDir);
            File.WriteAllText(Path.Combine(cvYamlDir, "clash-verge.yaml"),
                "secret:\r\nmode: rule\r\nexternal-controller-pipe: \"\\\\\\\\.\\\\pipe\\\\cs-escaped-pipe\"\r\n", Encoding.UTF8);
            var yCfg = new RoutesConfig { ClashVergeDataDir = cvYamlDir };
            MihomoControllerInfo yPipe = MihomoApiClient.ResolveController(yCfg);
            Check(yPipe != null && yPipe.IsPipe && yPipe.PipeName == "cs-escaped-pipe" && yPipe.Secret == "",
                  "C# YAML parser failed on empty secret newline or escaped double-quoted pipe");
            File.WriteAllText(Path.Combine(cvYamlDir, "clash-verge.yaml"),
                "secret: null\r\nexternal-controller: :9097 # comment\r\n", Encoding.UTF8);
            MihomoControllerInfo yHttp = MihomoApiClient.ResolveController(yCfg);
            Check(yHttp != null && !yHttp.IsPipe && yHttp.BaseUrl == "http://127.0.0.1:9097" && yHttp.Secret == "",
                  "C# YAML parser failed on null secret or :9097 normalization");
            Check(MihomoApiClient.NormalizeHttpControllerUrl("0.0.0.0:9097") == "http://127.0.0.1:9097",
                  "C# NormalizeHttpControllerUrl failed on 0.0.0.0:9097");
            Check(MihomoApiClient.NormalizeHttpControllerUrl("http://0.0.0.0:9097") == "http://127.0.0.1:9097",
                  "C# NormalizeHttpControllerUrl failed on http://0.0.0.0:9097");
            Check(MihomoApiClient.NormalizeHttpControllerUrl("https://0.0.0.0:9097") == "https://127.0.0.1:9097",
                  "C# NormalizeHttpControllerUrl failed on https://0.0.0.0:9097");

            // 1. Real loopback HTTP Clash API mock server (runs in both sandbox and desktop; verifies req.Proxy = null bypasses HTTP_PROXY)
            string httpSelected = "AUTO";
            bool httpRefreshed = false;
            string httpErr = null;
            var tcpListener = new TcpListener(IPAddress.Loopback, 0);
            tcpListener.Start();
            int httpPort = ((IPEndPoint)tcpListener.LocalEndpoint).Port;
            string usGrpEnc = Uri.EscapeDataString("美国出口");
            Task httpServerTask = Task.Run(delegate()
            {
                try
                {
                    for (int n = 0; n < 6; n++)
                    {
                        using (var client = tcpListener.AcceptTcpClient())
                        using (var ns = client.GetStream())
                        {
                            byte[] buf = new byte[4096];
                            using (var ms = new MemoryStream())
                            {
                                int headerEnd = -1, contentLen = 0;
                                while (true)
                                {
                                    int r = ns.Read(buf, 0, buf.Length);
                                    if (r <= 0) break;
                                    ms.Write(buf, 0, r);
                                    byte[] all = ms.ToArray();
                                    if (headerEnd < 0)
                                    {
                                        for (int i = 0; i <= all.Length - 4; i++)
                                        {
                                            if (all[i] == 13 && all[i + 1] == 10 && all[i + 2] == 13 && all[i + 3] == 10)
                                            {
                                                headerEnd = i;
                                                string hs = Encoding.ASCII.GetString(all, 0, headerEnd);
                                                var m = System.Text.RegularExpressions.Regex.Match(hs, @"(?i)Content-Length:\s*(\d+)");
                                                if (m.Success) contentLen = int.Parse(m.Groups[1].Value);
                                                break;
                                            }
                                        }
                                    }
                                    if (headerEnd >= 0 && (all.Length - (headerEnd + 4)) >= contentLen) break;
                                }
                                byte[] raw = ms.ToArray();
                                string head = Encoding.ASCII.GetString(raw, 0, headerEnd);
                                string body = contentLen > 0 ? Encoding.UTF8.GetString(raw, headerEnd + 4, contentLen) : "";
                                string[] reqParts = head.Split(new[] { "\r\n" }, StringSplitOptions.None)[0].Split(' ');
                                string meth = reqParts[0], path = reqParts[1];
                                string resp;
                                if (head.IndexOf("Authorization: Bearer http-sec", StringComparison.Ordinal) < 0)
                                    resp = "HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n{\"message\":\"unauthorized\"}";
                                else if (meth == "GET" && path == "/proxies")
                                    resp = "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"proxies\":{\"美国出口\":{\"name\":\"美国出口\",\"type\":\"Selector\",\"now\":\"" + httpSelected + "\",\"all\":[\"v2rayN-16880\",\"JP-VLESS+Reality\",\"中文节点\"]},\"JP-VLESS+Reality\":{\"name\":\"JP-VLESS+Reality\",\"type\":\"Vless\",\"history\":[{\"delay\":48}]}}}";
                                else if (meth == "PUT" && path == "/proxies/" + usGrpEnc)
                                {
                                    var d = serializer.Deserialize<Dictionary<string, object>>(body);
                                    httpSelected = (string)d["name"];
                                    resp = "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n";
                                }
                                else if (meth == "GET" && path.StartsWith("/group/" + usGrpEnc + "/delay?", StringComparison.Ordinal))
                                    resp = "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"JP-VLESS+Reality\":48,\"中文节点\":92}";
                                else if (meth == "GET" && path == "/providers/proxies")
                                    resp = "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"providers\":{\"my-sub\":{\"vehicleType\":\"HTTP\",\"proxies\":[{\"name\":\"dmit\",\"type\":\"Vless\",\"history\":[{\"delay\":160}]}]}}}";
                                else if (meth == "PUT" && path == "/providers/proxies/my-sub")
                                {
                                    httpRefreshed = true;
                                    resp = "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n";
                                }
                                else
                                    resp = "HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n{\"message\":\"not found\"}";
                                byte[] outB = Encoding.UTF8.GetBytes(resp);
                                ns.Write(outB, 0, outB.Length);
                                ns.Flush();
                            }
                        }
                    }
                }
                catch (Exception ex) { httpErr = ex.Message; }
                finally { tcpListener.Stop(); }
            });

            var httpCtrl = new MihomoControllerInfo { IsPipe = false, BaseUrl = "http://127.0.0.1:" + httpPort, Secret = "http-sec", Source = "test-http" };
            string apiErr;
            Dictionary<string, MihomoProxyInfo> snap;
            Dictionary<string, int> delays;
            int refCnt;
            IWebProxy savedDefaultWebProxy = WebRequest.DefaultWebProxy;
            try
            {
                // .NET Framework WebProxy hardcodes IsBypassed(loopback)=true; use custom IWebProxy to force proxy if req.Proxy=null is omitted.
                WebRequest.DefaultWebProxy = new ForcedBlackholeProxy();
                Check(MihomoApiClient.GetProxiesSnapshot(httpCtrl, out snap, out apiErr) && snap.ContainsKey("美国出口") && snap["美国出口"].Now == "AUTO" &&
                      snap.ContainsKey("dmit") && snap["dmit"].Type == "Vless" && snap["dmit"].LastDelay == 160,
                      "C# HTTP GetProxiesSnapshot (including provider merge) failed: " + apiErr);
                Check(MihomoApiClient.SwitchGroupNode(httpCtrl, "美国出口", "中文节点", out apiErr) && httpSelected == "中文节点",
                      "C# HTTP SwitchGroupNode UTF-8 failed: " + apiErr);
                Check(MihomoApiClient.MeasureGroupDelays(httpCtrl, "美国出口", out delays, out apiErr) && delays["JP-VLESS+Reality"] == 48,
                      "C# HTTP MeasureGroupDelays failed: " + apiErr);
                Check(MihomoApiClient.RefreshHttpProviders(httpCtrl, out refCnt, out apiErr) && refCnt == 1 && httpRefreshed,
                      "C# HTTP RefreshHttpProviders failed: " + apiErr);
                Check(httpServerTask.Wait(3000) && httpErr == null, "Mock C# HTTP server failed: " + httpErr);
            }
            finally
            {
                WebRequest.DefaultWebProxy = savedDefaultWebProxy;
                try { tcpListener.Stop(); } catch { }
            }

            // 2. Mock Named Pipe server for C# MihomoApiClient (probe first: AppContainer sandbox isolates \\.\pipe\ loopback)
            bool canLoopbackPipe = false;
            string probePipe = "xq-probe-pipe-" + Guid.NewGuid().ToString("N");
            NamedPipeServerStream probeSrv = null;
            try
            {
                probeSrv = new NamedPipeServerStream(probePipe, PipeDirection.InOut, 1);
                var waitTask = Task.Run(delegate() { try { probeSrv.WaitForConnection(); } catch { } });
                using (var probeCli = new NamedPipeClientStream(".", probePipe, PipeDirection.InOut))
                {
                    try { probeCli.Connect(250); canLoopbackPipe = true; } catch { }
                }
            }
            catch { }
            finally { try { if (probeSrv != null) probeSrv.Dispose(); } catch { } }

            if (canLoopbackPipe)
            {
                string pipeName = "xq-cs-pipe-" + Guid.NewGuid().ToString("N");
                string selectedNode = "AUTO";
                bool refreshed = false;
                string serverErr = null;
                Task serverTask = Task.Run(delegate()
                {
                    try
                    {
                        for (int n = 0; n < 6; n++)
                        {
                            using (var srv = new NamedPipeServerStream(pipeName, PipeDirection.InOut, 1))
                            {
                                srv.WaitForConnection();
                                byte[] buf = new byte[4096];
                                using (var ms = new MemoryStream())
                                {
                                    int headerEnd = -1, contentLen = 0;
                                    while (true)
                                    {
                                        int r = srv.Read(buf, 0, buf.Length);
                                        if (r <= 0) break;
                                        ms.Write(buf, 0, r);
                                        byte[] all = ms.ToArray();
                                        if (headerEnd < 0)
                                        {
                                            for (int i = 0; i <= all.Length - 4; i++)
                                            {
                                                if (all[i] == 13 && all[i + 1] == 10 && all[i + 2] == 13 && all[i + 3] == 10)
                                                {
                                                    headerEnd = i;
                                                    string hs = Encoding.ASCII.GetString(all, 0, headerEnd);
                                                    var m = System.Text.RegularExpressions.Regex.Match(hs, @"(?i)Content-Length:\s*(\d+)");
                                                    if (m.Success) contentLen = int.Parse(m.Groups[1].Value);
                                                    break;
                                                }
                                            }
                                        }
                                        if (headerEnd >= 0 && (all.Length - (headerEnd + 4)) >= contentLen) break;
                                    }
                                    byte[] raw = ms.ToArray();
                                    string head = Encoding.ASCII.GetString(raw, 0, headerEnd);
                                    string body = contentLen > 0 ? Encoding.UTF8.GetString(raw, headerEnd + 4, contentLen) : "";
                                    string[] reqParts = head.Split(new[] { "\r\n" }, StringSplitOptions.None)[0].Split(' ');
                                    string meth = reqParts[0], path = reqParts[1];
                                    string resp;
                                    if (head.IndexOf("Authorization: Bearer cs-sec", StringComparison.Ordinal) < 0)
                                        resp = "HTTP/1.0 401 Unauthorized\r\nConnection: close\r\n\r\n{\"message\":\"unauthorized\"}";
                                    else if (meth == "GET" && path == "/proxies")
                                        resp = "HTTP/1.0 200 OK\r\nConnection: close\r\n\r\n{\"proxies\":{\"美国出口\":{\"name\":\"美国出口\",\"type\":\"Selector\",\"now\":\"" + selectedNode + "\",\"all\":[\"v2rayN-16880\",\"JP-VLESS+Reality\",\"中文节点\"]},\"JP-VLESS+Reality\":{\"name\":\"JP-VLESS+Reality\",\"type\":\"Vless\",\"history\":[{\"delay\":48}]}}}";
                                    else if (meth == "PUT" && path == "/proxies/" + usGrpEnc)
                                    {
                                        var d = serializer.Deserialize<Dictionary<string, object>>(body);
                                        selectedNode = (string)d["name"];
                                        resp = "HTTP/1.0 204 No Content\r\nConnection: close\r\n\r\n";
                                    }
                                    else if (meth == "GET" && path.StartsWith("/group/" + usGrpEnc + "/delay?", StringComparison.Ordinal))
                                        resp = "HTTP/1.0 200 OK\r\nConnection: close\r\n\r\n{\"JP-VLESS+Reality\":48,\"中文节点\":92}";
                                    else if (meth == "GET" && path == "/providers/proxies")
                                        resp = "HTTP/1.0 200 OK\r\nConnection: close\r\n\r\n{\"providers\":{\"my-sub\":{\"vehicleType\":\"HTTP\",\"proxies\":[{\"name\":\"dmit\",\"type\":\"Vless\",\"history\":[{\"delay\":160}]}]}}}";
                                    else if (meth == "PUT" && path == "/providers/proxies/my-sub")
                                    {
                                        refreshed = true;
                                        resp = "HTTP/1.0 204 No Content\r\nConnection: close\r\n\r\n";
                                    }
                                    else
                                        resp = "HTTP/1.0 404 Not Found\r\nConnection: close\r\n\r\n{\"message\":\"not found\"}";
                                    byte[] outB = Encoding.UTF8.GetBytes(resp);
                                    srv.Write(outB, 0, outB.Length);
                                    srv.Flush();
                                }
                            }
                        }
                    }
                    catch (Exception ex) { serverErr = ex.Message; }
                });
                Thread.Sleep(80);
                var ctrl = new MihomoControllerInfo { IsPipe = true, PipeName = pipeName, Secret = "cs-sec", Source = "test" };
                Check(MihomoApiClient.GetProxiesSnapshot(ctrl, out snap, out apiErr) && snap.ContainsKey("美国出口") && snap["美国出口"].Now == "AUTO" &&
                      snap.ContainsKey("dmit") && snap["dmit"].Type == "Vless" && snap["dmit"].LastDelay == 160,
                      "C# Pipe GetProxiesSnapshot (including provider merge) failed: " + apiErr);
                Check(MihomoApiClient.SwitchGroupNode(ctrl, "美国出口", "中文节点", out apiErr) && selectedNode == "中文节点",
                      "C# Pipe SwitchGroupNode UTF-8 failed: " + apiErr);
                Check(MihomoApiClient.MeasureGroupDelays(ctrl, "美国出口", out delays, out apiErr) && delays["JP-VLESS+Reality"] == 48,
                      "C# Pipe MeasureGroupDelays failed: " + apiErr);
                Check(MihomoApiClient.RefreshHttpProviders(ctrl, out refCnt, out apiErr) && refCnt == 1 && refreshed,
                      "C# Pipe RefreshHttpProviders failed: " + apiErr);
                Check(serverTask.Wait(3000) && serverErr == null, "Mock C# pipe server failed: " + serverErr);

                // 3. Silent Named Pipe timeout test (.NET Framework 4.x ReadAsync ignores CancellationToken without CancelIoEx)
                string silentPipe = "xq-cs-silent-" + Guid.NewGuid().ToString("N");
                var releaseSilent = new ManualResetEventSlim(false);
                var silentSrvReady = new ManualResetEventSlim(false);
                Task silentServerTask = Task.Run(delegate()
                {
                    try
                    {
                        using (var srv = new NamedPipeServerStream(silentPipe, PipeDirection.InOut, 1))
                        {
                            silentSrvReady.Set();
                            srv.WaitForConnection();
                            // Intentionally never write any bytes until client finishes or test releases.
                            releaseSilent.Wait(5000);
                        }
                    }
                    catch { }
                });
                Check(silentSrvReady.Wait(1500), "Silent pipe server did not start");
                Thread.Sleep(40);
                var silentCtrl = new MihomoControllerInfo { IsPipe = true, PipeName = silentPipe, Secret = "cs-sec", Source = "test-silent" };
                string silentResp = null;
                string silentErr = null;
                var swSilent = Stopwatch.StartNew();
                Task<bool> silentClientTask = Task.Run(delegate()
                {
                    string r, e;
                    bool ok = MihomoApiClient.SendRequest(silentCtrl, "GET", "/proxies", null, 350, out r, out e);
                    silentResp = r;
                    silentErr = e;
                    return ok;
                });
                bool finishedInTime = silentClientTask.Wait(2000);
                swSilent.Stop();
                releaseSilent.Set();
                silentServerTask.Wait(2000);
                Check(finishedInTime, "C# Pipe SendRequest hung past 2000ms on silent server (CancelIoEx missing)");
                Check(!silentClientTask.Result && silentErr != null && silentErr.IndexOf("超时", StringComparison.Ordinal) >= 0,
                      "C# Pipe silent server should fail with timeout error, got ok=" + silentClientTask.Result + " err=" + silentErr);
                Check(swSilent.ElapsedMilliseconds >= 250 && swSilent.ElapsedMilliseconds < 1800,
                      "Unexpected silent pipe timeout duration: " + swSilent.ElapsedMilliseconds + "ms");
            }
            else
            {
                Console.WriteLine("SKIP tray Named Pipe loopback (AppContainer/sandbox isolates \\\\.\\pipe\\ namespace)");
            }
        }
        finally
        {
            Directory.Delete(tmpDir, true);
        }
    }

    private static void CheckElevatedHashPinnedWriteScript(string tmpDir)
    {
        // Include ASCII single quote and all Unicode curly single quotes (U+2018-U+201B) in path to verify safe PowerShell quoting.
        string quotedDir = Path.Combine(tmpDir, "O'Brien \u2018a\u2019 \u201ab\u201b");
        Directory.CreateDirectory(quotedDir);
        string destPath = Path.Combine(quotedDir, "app-config.json");
        string stagedPath = Path.Combine(quotedDir, "staged.json");
        byte[] origBytes = Encoding.UTF8.GetBytes("{\"orig\":1}");
        byte[] newBytes = Encoding.UTF8.GetBytes("{\"updated\":2}");
        File.WriteAllBytes(destPath, origBytes);
        string origHash = ConfigHelper.ComputeSha256Hex(origBytes);
        string newHash = ConfigHelper.ComputeSha256Hex(newBytes);

        string testMutex = @"Local\XqWinTunConfigTest_" + Guid.NewGuid().ToString("N");
        string save = ConfigHelper.BuildElevatedConfigWriteScript(stagedPath, destPath, origHash, newHash, false);
        string sync = ConfigHelper.BuildElevatedConfigWriteScript(stagedPath, destPath, origHash, newHash, true);
        const string sharedMutex = @"Global\XqWinTunConfig_v1";
        Check(save.Contains(sharedMutex) && sync.Contains(sharedMutex), "Missing shared write lock");
        save = save.Replace(sharedMutex, testMutex);
        sync = sync.Replace(sharedMutex, testMutex);
        const string mock = @"
function Get-Service {
    $o = [pscustomobject]@{ Status = 'Running' }
    $o | Add-Member ScriptMethod WaitForStatus {}
    $o | Add-Member ScriptMethod Refresh {}
    $o
}
function Restart-Service {}
function Start-Service { throw 'unexpected start' }
function Stop-Service { throw 'unexpected stop' }
function Start-Sleep {}
";
        File.WriteAllText(stagedPath, "tampered");
        Check(RunPwshEncoded(mock + sync) == 10 && ConfigHelper.ElevatedError(10).Contains("SHA-256"),
              "Tampered staged JSON was not rejected");
        Check(ConfigHelper.ComputeFileSha256Hex(destPath) == origHash && !File.Exists(destPath + ".bak"),
              "Tampered staged JSON modified dest or bak");

        File.WriteAllBytes(stagedPath, newBytes);
        using (var mutex = new Mutex(true, testMutex))
        {
            try { Check(RunPwshEncoded(mock + save) == 11, "Write lock conflict was ignored"); }
            finally { mutex.ReleaseMutex(); }
        }
        File.WriteAllText(destPath, "concurrent");
        Check(RunPwshEncoded(mock + save) == 12 && File.ReadAllText(destPath) == "concurrent" &&
              !File.Exists(destPath + ".bak"), "Concurrent disk edit was overwritten");

        // A failed save must restore the exact bytes, retry with the original hash, and preserve the backup.
        File.WriteAllBytes(destPath, origBytes);
        File.WriteAllText(destPath + ".bak", "prior backup");
        string failOnce = mock + "function Restart-Service { if (++$script:attempt -eq 1) { throw 'first' } }\r\n";
        Check(RunPwshEncoded(failOnce + save) == 17 && ConfigHelper.ComputeFileSha256Hex(destPath) == origHash &&
              File.ReadAllText(destPath + ".bak") == "prior backup",
              "Failed reload did not restore the original configuration");
        Check(RunPwshEncoded(mock + "function Restart-Service { throw 'always' }\r\n" + sync) == 16 &&
              ConfigHelper.ComputeFileSha256Hex(destPath) == origHash &&
              File.ReadAllText(destPath + ".bak") == "prior backup",
              "Failed recovery lost the last good backup or incorrectly reported success");
        Check(RunPwshEncoded(mock + save) == 0 && ConfigHelper.ComputeFileSha256Hex(destPath) == newHash &&
              ConfigHelper.ComputeFileSha256Hex(destPath + ".bak") == origHash, "Retry failed after rollback");
        Check(Directory.GetFiles(quotedDir, "*.rollback").Length == 0, "Rollback file leaked after retry");

        File.WriteAllBytes(destPath, origBytes);
        string edited = mock + "function Restart-Service { [IO.File]::WriteAllText($DestPath, 'external'); throw 'changed' }\r\n";
        Check(RunPwshEncoded(edited + save) == 14 && File.ReadAllText(destPath) == "external",
              "Rollback overwrote an unrelated edit");
        string[] previous = Directory.GetFiles(quotedDir, "*.rollback");
        Check(previous.Length == 1 && ConfigHelper.ComputeFileSha256Hex(previous[0]) == origHash,
              "Interrupted rollback lost the original file");
        File.Delete(destPath);
        string create = ConfigHelper.BuildElevatedConfigWriteScript(stagedPath, destPath, "MISSING", newHash, false)
            .Replace(sharedMutex, testMutex);
        Check(RunPwshEncoded(failOnce + create) == 17 && !File.Exists(destPath),
              "Failed first save left behind an invalid configuration");
        File.WriteAllBytes(destPath, origBytes);
        string stopped = mock.Replace("Status = 'Running'", "Status = 'Stopped'") +
            "function Restart-Service { throw 'must not start' }\r\n";
        Check(RunPwshEncoded(stopped + sync) == 0 && ConfigHelper.ComputeFileSha256Hex(destPath) == newHash,
              "Sync attempted to start a stopped service");

        // Keep the live state separate from the service controller's cached Status.
        File.WriteAllBytes(destPath, origBytes);
        File.WriteAllText(destPath + ".bak", "prior backup");
        string serviceLog = destPath + ".service";
        string stoppedSave = mock + @"
function Set-FakeStatus($status) {
    $script:state = $status
    [IO.File]::AppendAllText($DestPath + '.service', ',' + $status)
}
function Get-Service {
    $script:state = 'Stopped'
    [IO.File]::WriteAllText($DestPath + '.service', $state)
    $o = [pscustomobject]@{ Status = $state }
    $o | Add-Member ScriptMethod Refresh { $this.Status = $state }
    $o | Add-Member ScriptMethod WaitForStatus {
        param($expected, $timeout)
        if ($timeout -ne [TimeSpan]::FromSeconds(15)) { throw 'unexpected service timeout' }
        if ($expected -eq 'Stopped' -and $state -eq 'StopPending') { Set-FakeStatus 'Stopped' }
        $this.Refresh()
        if ($this.Status -ne $expected) { throw 'unexpected service status' }
    }
    $o
}
function Restart-Service($Name, [switch]$Force, $ErrorAction) {
    if ($Name -ne 'ProxiFyreService' -or !$Force -or $ErrorAction -ne 'Stop') { throw 'unexpected restart' }
    Set-FakeStatus 'Running'
}
function Stop-Service($Name, [switch]$Force, [switch]$NoWait, $ErrorAction) {
    if ($Name -ne 'ProxiFyreService' -or !$Force -or !$NoWait -or $ErrorAction -ne 'Stop') { throw 'unexpected stop' }
    Set-FakeStatus 'StopPending'
}
";
        using (File.Open(destPath + ".bak", FileMode.Open, FileAccess.Read, FileShare.None))
        {
            Check(RunPwshEncoded(stoppedSave + save) == 17 &&
                  ConfigHelper.ComputeFileSha256Hex(destPath) == origHash &&
                  File.ReadAllText(serviceLog) == "Stopped,Running,StopPending,Stopped",
                  "Failed backup promotion did not restore the file and wait for the service to stop");
        }
        Check(File.ReadAllText(destPath + ".bak") == "prior backup", "Failed promotion lost the prior backup");
        string dying = stoppedSave + "function Start-Sleep { Set-FakeStatus 'StopPending' }\r\n";
        Check(RunPwshEncoded(dying + save) == 17 && ConfigHelper.ComputeFileSha256Hex(destPath) == origHash &&
              File.ReadAllText(serviceLog) == "Stopped,Running,StopPending,Stopped",
              "An unstable start did not roll back and finish stopping");
        string failedStop = stoppedSave + @"
function Restart-Service { Set-FakeStatus 'Running'; throw 'restart' }
function Stop-Service { throw 'stop' }
";
        Check(RunPwshEncoded(failedStop + save) == 16 && ConfigHelper.ElevatedError(16).Contains("服务恢复失败") &&
              ConfigHelper.ComputeFileSha256Hex(destPath) == origHash &&
              File.ReadAllText(serviceLog) == "Stopped,Running" && File.ReadAllText(destPath + ".bak") == "prior backup",
              "Failed stop after a partial start did not report service recovery failure");
        Check(RunPwshEncoded(stoppedSave + save) == 0 && ConfigHelper.ComputeFileSha256Hex(destPath) == newHash &&
              ConfigHelper.ComputeFileSha256Hex(destPath + ".bak") == origHash &&
              File.ReadAllText(serviceLog) == "Stopped,Running", "Successful save did not leave the service running");
        Check(Directory.GetFiles(quotedDir, "*.tmp").Length == 0, "Leaked an atomic write temporary file");
        Check(RunPwshEncoded("exit 0", true) == 0,
              "A delay notification interrupted the pending background operation");
        string failed = mock + @"
function Start-Service { throw 'start' }
function Restart-Service { throw 'restart' }
function Stop-Service { throw 'stop' }
";
        Check(RunPwshEncoded(failed + ConfigHelper.BuildStartServiceScript(false)) == 21 &&
              RunPwshEncoded(failed + ConfigHelper.BuildStartServiceScript(true)) == 22 &&
              RunPwshEncoded(failed + ConfigHelper.StopServiceScript, true) == 23,
              "Service control actions did not report their final failure codes");
        string unstable = mock.Replace("Status = 'Running'", "Status = 'Stopped'") + "function Start-Service {}\r\n";
        Check(RunPwshEncoded(unstable + ConfigHelper.BuildStartServiceScript(false)) == 20 &&
              ConfigHelper.ElevatedError(20).Contains("随即停止"), "An unstable start lost its specific error");
    }

    private static int RunPwshEncoded(string script, bool checkTimeout = false)
    {
        // 私有事件保留先到的慢通知，避免依赖 pwsh 启动耗时和控制台输入编码。
        string gateName = @"Local\XqWinTunSlowTest_" + Guid.NewGuid().ToString("N");
        if (checkTimeout)
            script = "try { $gate = [Threading.EventWaitHandle]::OpenExisting('" + gateName + "'); " +
                "if (!$gate.WaitOne(15000)) { exit 99 } } catch { exit 99 } " +
                "finally { if ($gate) { $gate.Dispose() } }\r\n" + script;
        string encoded = ConfigHelper.EncodePowerShellCommand(script);
        var psi = new ProcessStartInfo(ConfigHelper.ElevatedPwshPath, "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded);
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        using (var gate = checkTimeout ? new EventWaitHandle(false, EventResetMode.ManualReset, gateName) : null)
        using (Process p = Process.Start(psi))
        {
            string error = null;
            int notifications = 0;
            Task<bool> wait = Task.Run(delegate
            {
                if (!checkTimeout) p.WaitForExit();
                return ConfigHelper.WaitForElevatedProcess(p, 1, delegate
                {
                    notifications++;
                    if (checkTimeout) gate.Set();
                }, out error);
            });
            if (!wait.Wait(15000))
            {
                try { p.Kill(); } catch { }
                try { wait.Wait(2000); } catch (AggregateException) { }
                throw new Exception("pwsh.exe -EncodedCommand timed out");
            }
            bool ok = wait.Result;
            Check(p.HasExited && notifications == (checkTimeout ? 1 : 0),
                  "A delay notification released the operation early or was repeated");
            Check(ok == (p.ExitCode == 0) && ok == (error == null), "Process result mismatch");
            return p.ExitCode;
        }
    }

    public static int Main(string[] args)
    {
        try
        {
            var serializer = new JavaScriptSerializer();
            if (args[0] == "--socks")
            {
                int port = int.Parse(args[1]);
                int timeout = int.Parse(args[2]);
                if (args[3] == "connect")
                {
                    // A byte after the split reply must belong to the tunneled stream, even when coalesced.
                    using (var client = new TcpClient())
                    {
                        var probe = new ProbeResult();
                        byte[] request = { 5, 1, 0, 3, 1, 97, 1, 187 };
                        Check(ConfigHelper.SendSocksRequest(client, "127.0.0.1", port, timeout, request, probe),
                              "Split CONNECT rejected");
                        Check(client.GetStream().ReadByte() == 42, "CONNECT overread or left trailing bytes");
                        Console.WriteLine(serializer.Serialize(probe));
                    }
                    return 0;
                }
                // "shell" is the terminal menu's own probe, with its fixed 2000 ms timeout instead of <timeout>.
                var result = args[3] == "reject" ? ConfigHelper.ProbeSocks5AndEgress("127.0.0.1", port, timeout)
                    : args[3] == "shell" ? ConfigHelper.ProbeForShell("127.0.0.1", port)
                    : ConfigHelper.ProbeLocalCapabilities("127.0.0.1", port, timeout);
                Console.WriteLine(serializer.Serialize(result));
                return 0;
            }
            var cases = serializer.Deserialize<Fixture[]>(File.ReadAllText(args[0]));
            foreach (var test in cases) CheckConfig(test);
            Console.WriteLine("PASS tray validation and repair for {0} shared cases", cases.Length);
            CheckListEdits(serializer);
            CheckForm();
            Console.WriteLine("PASS tray list edits, launcher protection, endpoint, pending edits and shell warnings");
            CheckShellLaunch(args[1]);
            Console.WriteLine("PASS tray terminal submenu command lines and environment cleanup");
            CheckSessions();
            CheckVerifyOutput();
            CheckConfigFormLayout();
            Console.WriteLine("PASS 托盘会话树、自检命令行、环境清理、JSON 解析与脱敏");
            CheckMultiRouteAndMihomoClient(serializer);
            Console.WriteLine("PASS tray multi-route slot merge, routes.json round-trip and Mihomo Named Pipe API");
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 1;
        }
    }
}

// Compiled together with xq-tun-tray.cs so the offline tests use the real Framework helpers.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Sockets;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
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
    }

    private static void CheckForm()
    {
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
    }

    // Run the exact command line the tray builds against a stub control script.
    private static void CheckShellLaunch(string realScript)
    {
        bool rejected = false;
        try { Program.BuildShellArguments("x.ps1", "JP"); } catch (ArgumentException) { rejected = true; }
        Check(rejected, "Unsupported region accepted");
        Check(Program.BuildShellArguments("x.ps1", null) == Program.BuildShellArguments("x.ps1", ""),
              "Null region should be treated identically to empty default region");
        Check(Program.IsControlScriptCompatible(realScript), "Repository xq_wintun.ps1 lacks " + Program.TrayApiMarker);

        string pwsh = Program.FindPwsh();
        Check(pwsh != null, "pwsh.exe not found");
        // PowerShell treats ' \u2018 \u2019 \u201a \u201b as single quotes; the path must survive all of them.
        string dir = Path.Combine(Path.GetTempPath(),
            "xq tray 'a' O\u2019Brien \u2018b\u2019 \u201ac\u201b " + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        try
        {
            string stub = Path.Combine(dir, "xq_wintun.ps1");
            File.WriteAllText(stub, "function xq_wintun { 'ARGS|' + ($args -join ' ') + '|' + $env:XQ_WINTUN_ACTIVE + '|' + $env:XQ_WINTUN_REGION + '|' + $env:TZ }");
            Check(!Program.IsControlScriptCompatible(stub), "Script without the tray marker accepted");
            // From a regional session: session markers and region variables must not leak.
            Check(RunShell(pwsh, stub, "US", true) == "ARGS|shell -US|||", "US launch from a regional session");
            Check(RunShell(pwsh, stub, "SG", true) == "ARGS|shell -SG|||", "SG launch from a regional session");
            // Default launch from a plain tray keeps the inherited timezone (both "" and null region).
            Check(RunShell(pwsh, stub, "", false) == "ARGS|shell|||UTC", "Default launch keeps inherited TZ");
            Check(RunShell(pwsh, stub, null, false) == "ARGS|shell|||UTC", "Null-region default launch keeps inherited TZ");
        }
        finally
        {
            Directory.Delete(dir, true);
        }
    }

    private static string RunShell(string pwsh, string stub, string region, bool fromRegionalSession)
    {
        var psi = new ProcessStartInfo(pwsh, Program.BuildShellArguments(stub, region));
        psi.UseShellExecute = false;
        psi.RedirectStandardOutput = true;
        psi.EnvironmentVariables["XQ_WINTUN_ACTIVE"] = "1";
        psi.EnvironmentVariables["XQ_WINTUN_ROOT_PID"] = "1234";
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
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 1;
        }
    }
}

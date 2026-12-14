// Compiled together with xq-tun-tray.cs so the offline tests use the real Framework helpers.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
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
    }

    public static int Main(string[] args)
    {
        try
        {
            var serializer = new JavaScriptSerializer();
            var cases = serializer.Deserialize<Fixture[]>(File.ReadAllText(args[0]));
            foreach (var test in cases) CheckConfig(test);
            Console.WriteLine("PASS tray validation and repair for {0} shared cases", cases.Length);
            CheckListEdits(serializer);
            CheckForm();
            Console.WriteLine("PASS tray list edits, launcher protection, endpoint, pending edits and shell warnings");
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 1;
        }
    }
}

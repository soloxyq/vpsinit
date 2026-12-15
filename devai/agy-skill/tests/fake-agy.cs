using System; using System.Diagnostics; using System.IO; using System.Linq; using System.Reflection; using System.Runtime.InteropServices; using System.Text; using System.Threading;
using Microsoft.Win32.SafeHandles;
// Stands in for agy.exe in run-fake-tests.ps1. Reads the prompt from stdin and prints one line of JSON like agy's, with
// what the wrapper passed: argv (exact), cwd, its own path (exe), and when the process started and when it began to read
// stdin, in 100 ns units of a clock that every process shares and that setting the system time does not move.
// Words in the prompt and a few --model values make it act out agy's other outcomes.
class FakeAgy {
    [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int which);
    static string Esc(string s) {
        var b = new StringBuilder();
        foreach (char c in s) {
            if (c == '\\') b.Append("\\\\"); else if (c == '"') b.Append("\\\"");
            else if (c < ' ') b.AppendFormat("\\u{0:x4}", (int)c); else b.Append(c);
        }
        return b.ToString();
    }
    static string Arg(string[] args, string name) {
        int i = Array.IndexOf(args, name);
        return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
    }
    static long Now() { return (long)(Stopwatch.GetTimestamp() * (10000000.0 / Stopwatch.Frequency)); }
    static string ReadyEvent(int pid) { return "Local\\fake-agy-child-ready-" + pid; }
    // A child that inherits the run's stdout and stderr and holds them open for 10 minutes, as a server agy started
    // would: tests see whether stopping a run ends its whole process tree, and whether a run whose output stays open is
    // collected. Given the handle of that stdout and agy's process id, the child writes to it the moment agy has exited;
    // agy waits until the child is ready for that, so what the child writes never comes late.
    static void StartChild(string arguments) {
        var child = new ProcessStartInfo(Assembly.GetEntryAssembly().Location, "--fake-child" + (arguments == null ? "" : " " + arguments));
        child.UseShellExecute = false; child.CreateNoWindow = true;
        Process.Start(child);
    }
    static int Main(string[] args) {
        long started = Now();
        if (args.Length >= 1 && args[0] == "--fake-child") {
            if (args.Length == 3) {
                Process agy = Process.GetProcessById(int.Parse(args[2]));
                using (var ready = EventWaitHandle.OpenExisting(ReadyEvent(agy.Id))) ready.Set();
                agy.WaitForExit();
                var output = new FileStream(new SafeFileHandle(new IntPtr(long.Parse(args[1])), false), FileAccess.Write);
                // JSON objects that are not agy's result, though each line names both of its keys: one has only a
                // conversation_id as a key, the other only a status.
                byte[] lines = Encoding.ASCII.GetBytes("{\"conversation_id\":\"fake-child\",\"said\":\"status\"}\n" +
                    "{\"status\":\"CHILD\",\"said\":\"conversation_id\",\"msg\":\"fake child: lines after agy exited\"}\n");
                output.Write(lines, 0, lines.Length); output.Flush();
            }
            Thread.Sleep(600000); return 0;
        }
        // A file for each run started, so a test can tell which runs had started. With FAKE_AGY_AWAIT_STARTED, a run then
        // waits (up to 10 s) until that many have started, so that none ends before the others are up.
        string startDir = Environment.GetEnvironmentVariable("FAKE_AGY_START_DIR");
        if (!string.IsNullOrEmpty(startDir)) {
            File.WriteAllText(Path.Combine(startDir, Process.GetCurrentProcess().Id + ".started"), "");
            int awaited;
            if (int.TryParse(Environment.GetEnvironmentVariable("FAKE_AGY_AWAIT_STARTED"), out awaited)) {
                var waiting = Stopwatch.StartNew();
                while (Directory.GetFiles(startDir, "*.started").Length < awaited && waiting.ElapsedMilliseconds < 10000) Thread.Sleep(20);
            }
        }
        var utf8 = new UTF8Encoding(false);
        int delay;
        if (int.TryParse(Environment.GetEnvironmentVariable("FAKE_AGY_READ_DELAY_MS"), out delay)) Thread.Sleep(delay);
        // Taken before reading: reading to the end also waits for the wrapper to close stdin.
        long reading = Now();
        string input = new StreamReader(Console.OpenStandardInput(), utf8).ReadToEnd();
        var stdout = new StreamWriter(Console.OpenStandardOutput(), utf8); stdout.AutoFlush = true;
        var stderr = new StreamWriter(Console.OpenStandardError(), utf8); stderr.AutoFlush = true;
        string model = Arg(args, "--model"), schema = Arg(args, "--json-schema");

        // agy's own failures. A bad flag or schema prints no JSON at all; an unknown model prints an ERROR result.
        if (model == "usage-error") { stderr.WriteLine("flags provided but not defined: -fake"); return 2; }
        if (schema != null && schema.Contains("\"array\"")) {
            stderr.WriteLine("Error: invalid --json-schema: schema root \"type\" must be \"object\", got array"); return 1;
        }
        if (model == "unknown") {
            string error = "invalid model selection (--model \"unknown\" --effort \"\"): model unknown is not recognized";
            stderr.WriteLine("error: " + error);
            stdout.Write("{\"conversation_id\":\"\",\"status\":\"ERROR\",\"response\":\"\",\"error\":\"" + Esc(error) + "\"}");
            return 1;
        }
        if (input.Contains("CRASH")) return -1073741819;   // 0xC0000005, as an access violation ends a process
        // Output that is not agy's result: a bare value on stdout with an unprefixed error, nothing at all, an array
        // holding a result, or before an abnormal end just a JSON object of some other process's (a log line).
        if (input.Contains("SCALAR")) { stdout.Write("12345"); stderr.WriteLine("something went wrong"); return 1; }
        if (input.Contains("SILENT")) return 0;
        if (input.Contains("ARRAY")) { stdout.Write("[{\"status\":\"SUCCESS\",\"conversation_id\":\"fake-conv\",\"response\":\"x\"}]"); return 0; }
        if (input.Contains("LOGONLY")) { stdout.Write("{\"level\":\"info\",\"msg\":\"listening\"}\n"); return 1; }
        // An exhausted quota as agy reports one: an AGY_ERROR line, an ERROR result and exit code 3.
        if (input.Contains("QUOTA")) {
            stderr.WriteLine("AGY_ERROR: {\"short_error\":\"quota exhausted\",\"status\":\"RESOURCE_EXHAUSTED\",\"retryable\":false,\"reason\":\"quota\"}");
            stdout.Write("{\"status\":\"ERROR\",\"conversation_id\":\"fake-conv\",\"response\":\"\",\"error\":\"quota exhausted\",\"finished_reason\":\"error\"}");
            return 3;
        }
        if (input.Contains("NOTICE")) stderr.WriteLine("warning: fake notice");
        // Notices among other stderr lines, more than the report shows.
        if (input.Contains("NOISY"))
            foreach (string line in new[] { "debug: noise before", "warning: w1", "noise in between", "warning: w2", "warning: w3", "warning: w4", "warning: w5" }) stderr.WriteLine(line);
        // SPAWNTALK: other text around agy's result line on the same stdout. Before it: a JSON line that is not a result,
        // a line with both of a result's keys (agy's own line comes last, so that one counts), then text with no line
        // end, which agy's line follows on the same line; agy's line itself starts with another key, as a later agy
        // might write it. After it: the child's two lines.
        if (input.Contains("SPAWNTALK")) {
            int self = Process.GetCurrentProcess().Id;
            using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, ReadyEvent(self))) {
                StartChild(GetStdHandle(-11).ToInt64() + " " + self);
                ready.WaitOne(10000);
            }
            stdout.Write("{\"level\":\"info\",\"msg\":\"fake: a line before the result\"}\n" +
                "{\"conversation_id\":\"early\",\"status\":\"EARLY\",\"msg\":\"fake: an earlier line with both keys\"}\n" +
                "fake: text with no line end, then ");
        } else if (input.Contains("SPAWN")) StartChild(null);
        // Runs still going when the wrapper fails or is stopped, or one that outlives the hard limit.
        if (input.Contains("HANG")) Thread.Sleep(600000);
        if (input.Contains("SLEEP")) Thread.Sleep(60000);

        string all = string.Join(" ", args);
        string response = "ARGS: " + all + " || PROMPT: " + input.Trim();
        string extra = "";
        if (schema != null) {
            // Values that a round trip through PowerShell objects would change: the answer must keep them as written.
            // The Chinese text is written as escapes: the file stays ASCII, so it means the same whatever encoding csc assumes.
            string obj = "{\"when\":\"2026-12-14T00:00:00+05:00\",\"n\":0.1000000000000000000001,\"text\":\"\u4e2d\u6587\"}";
            extra = ",\"structured_output\":" + obj;
            response = "RESPONSE " + obj;
        }
        // Keys that differ only in case, which PowerShell's ConvertFrom-Json refuses without -AsHashtable.
        if (input.Contains("CASEKEYS")) extra += ",\"extra\":{\"Key\":1,\"key\":2}";
        // A refused action and no answer, as when agy needed an action it was not allowed to take.
        if (input.Contains("DENIED")) { response = ""; extra += ",\"denied_actions\":[{\"action\":\"write_file\",\"display_name\":\"Write File\"}]"; }
        string argv = string.Join(",", args.Select(a => "\"" + Esc(a) + "\""));
        // Ends with a newline, as agy's line does.
        string lead = input.Contains("SPAWNTALK") ? "\"duration_seconds\":0," : "";
        stdout.Write("{" + lead + "\"status\":\"SUCCESS\",\"conversation_id\":\"fake-conv\",\"response\":\"" + Esc(response) + "\"" + extra +
            ",\"usage\":{\"input_tokens\":11,\"output_tokens\":22,\"thinking_tokens\":33},\"argv\":[" + argv + "],\"cwd\":\"" +
            Esc(Environment.CurrentDirectory) + "\",\"exe\":\"" + Esc(Assembly.GetEntryAssembly().Location) + "\",\"started\":" +
            started + ",\"reading\":" + reading + "}\n");
        return 0;
    }
}

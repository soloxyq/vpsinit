using System; using System.Diagnostics; using System.IO; using System.Linq; using System.Reflection; using System.Runtime.InteropServices; using System.Text; using System.Threading;
using Microsoft.Win32.SafeHandles;
// Stands in for agy.exe in run-fake-tests.ps1. Reads the prompt from stdin and prints agy's stream-json events, one per
// line: init, the steps (the answer comes in two pieces) and the result, whose object also holds what the wrapper
// passed: argv (exact), cwd, its own path (exe), and when the process started and when it began to read stdin, in 100 ns
// units of a clock that every process shares and that setting the system time does not move. Any --output-format but
// stream-json is refused, so a wrapper that stopped asking for the stream fails the checks. Words in the prompt and a
// few --model values make it act out agy's other outcomes.
class FakeAgy {
    static string conversationId;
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
    // Lines of agy's stream, each ending with a newline as agy's do.
    static string Init(string model) {
        return "{\"event\":\"init\",\"conversation_id\":\"" + conversationId + "\",\"init\":{\"model\":\"" + Esc(model ?? "") + "\",\"cwd\":\"" +
            Esc(Environment.CurrentDirectory) + "\"}}\n";
    }
    static string Step(int index, string state, string type, string more) {
        return "{\"event\":\"step_update\",\"step_update\":{\"conversation_id\":\"" + conversationId + "\",\"step_index\":" + index + ",\"state\":\"" + state +
            "\",\"step_type\":\"" + type + "\"" + more + "}}\n";
    }
    static string Piece(int index, string state, string text) { return Step(index, state, "agent_response", ",\"text_delta\":\"" + Esc(text) + "\""); }
    // A tool call that failed, as agy reports one: started, then failed with a message. Without tool_name, the name is
    // only in tool_info.
    static string Failed(int index, string tool, bool named, string message) {
        string info = (named ? ",\"tool_name\":\"" + tool + "\"" : "") + ",\"tool_info\":{\"name\":\"" + tool + "\",\"parameters\":{\"Path\":\"C:\\\\x\\\\blocked.txt\"}";
        return Step(index, "ACTIVE", "tool", info + "}") +
            Step(index, "ERROR", "tool", info + ",\"error\":{\"type\":\"TOOL_ERROR\",\"message\":\"" + Esc(message) + "\"}}");
    }
    // One a deny rule refused, with agy's message.
    static string Refused(int index, string tool) {
        return Failed(index, tool, true, "permission check failed for " + tool + ": Permission denied for " + tool +
            "(C:\\x\\blocked.txt). Matches user-configured deny rule.");
    }
    static string Result(string fields) { return "{\"event\":\"result\",\"result\":{" + fields + "}}\n"; }
    static int Main(string[] args) {
        long started = Now();
        if (args.Length >= 1 && args[0] == "--fake-child") {
            if (args.Length == 3) {
                Process agy = Process.GetProcessById(int.Parse(args[2]));
                using (var ready = EventWaitHandle.OpenExisting(ReadyEvent(agy.Id))) ready.Set();
                agy.WaitForExit();
                var output = new FileStream(new SafeFileHandle(new IntPtr(long.Parse(args[1])), false), FileAccess.Write);
                // Lines that are not agy's result, though each names a result: a result event without a result object, a
                // result object with status and conversation_id outside any event, and result events whose object lacks
                // a conversation_id, or has a status that is null or a conversation_id that is a number.
                byte[] lines = Encoding.ASCII.GetBytes("{\"event\":\"result\",\"said\":\"fake child: no result object\"}\n" +
                    "{\"result\":{\"status\":\"CHILD\",\"conversation_id\":\"fake-child\"},\"said\":\"fake child: lines after agy exited\"}\n" +
                    "{\"event\":\"result\",\"result\":{\"status\":\"CHILD\"}}\n" +
                    "{\"event\":\"result\",\"result\":{\"status\":null,\"conversation_id\":\"fake-child\"}}\n" +
                    "{\"event\":\"result\",\"result\":{\"status\":\"CHILD\",\"conversation_id\":7}}\n");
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
        var stdout = new StreamWriter(Console.OpenStandardOutput(), utf8); stdout.AutoFlush = true;
        var stderr = new StreamWriter(Console.OpenStandardError(), utf8); stderr.AutoFlush = true;
        // clean runs once per conversation, without reading a prompt. The tests supply any leftover files.
        if (args.Length > 0 && args[0] == "conversations") {
            File.AppendAllText(Environment.GetEnvironmentVariable("FAKE_AGY_CLEAN_LOG"), string.Join(" ", args) + "\n");
            Guid id;
            if (args.Length != 4 || args[1] != "clean" || args[2] != "--yes" || !Guid.TryParseExact(args[3], "D", out id)) return 2;
            if (args[3] == Environment.GetEnvironmentVariable("FAKE_AGY_FAIL_CLEAN")) {
                stderr.WriteLine("fake clean failed"); return 1;
            }
            stdout.WriteLine("Deleted 1 conversation(s), reclaimed 1 MB."); return 0;
        }
        int delay;
        if (int.TryParse(Environment.GetEnvironmentVariable("FAKE_AGY_READ_DELAY_MS"), out delay)) Thread.Sleep(delay);
        // Taken before reading: reading to the end also waits for the wrapper to close stdin.
        long reading = Now();
        string input = new StreamReader(Console.OpenStandardInput(), utf8).ReadToEnd();
        string model = Arg(args, "--model"), schema = Arg(args, "--json-schema"), format = Arg(args, "--output-format");
        if (format != "stream-json") { stderr.WriteLine("fake agy: only --output-format stream-json is supported, got " + (format ?? "none")); return 2; }
        string previous = Arg(args, "--conversation");
        conversationId = Esc(previous ?? Guid.NewGuid().ToString());
        // BADID and WRONGFOLLOWUP keep init and result in agreement. WRONGRESULT changes only the final id.
        if (input.Contains("BADID")) conversationId = "--older-than";
        if (input.Contains("WRONGFOLLOWUP")) conversationId = Guid.NewGuid().ToString();
        if (previous != null && input.Contains("MISSING")) {
            string error = "conversation \"" + previous + "\" not found";
            stderr.WriteLine("error: " + error);
            stdout.Write(Result("\"conversation_id\":\"" + conversationId + "\",\"status\":\"ERROR\",\"response\":\"\",\"error\":\"" + Esc(error) + "\",\"finished_reason\":\"error\""));
            return 1;
        }

        // agy's own failures. A bad flag or schema prints nothing on stdout; an unknown model prints only an ERROR result.
        if (model == "usage-error") { stderr.WriteLine("flags provided but not defined: -fake"); return 2; }
        if (schema != null && schema.Contains("\"array\"")) {
            stderr.WriteLine("Error: invalid --json-schema: schema root \"type\" must be \"object\", got array"); return 1;
        }
        if (model == "unknown") {
            string error = "invalid model selection (--model \"unknown\" --effort \"\"): model unknown is not recognized";
            stderr.WriteLine("error: " + error);
            stdout.Write(Result("\"conversation_id\":\"\",\"status\":\"ERROR\",\"response\":\"\",\"error\":\"" + Esc(error) + "\",\"finished_reason\":\"error\""));
            return 1;
        }
        if (input.Contains("CRASH")) return -1073741819;   // 0xC0000005, as an access violation ends a process
        // Output that is not agy's result: a bare value on stdout with an unprefixed error, nothing at all, an array
        // holding a result event, or before an abnormal end just a JSON object of some other process's (a log line
        // that has an "event" key too).
        if (input.Contains("SCALAR")) { stdout.Write("12345"); stderr.WriteLine("something went wrong"); return 1; }
        if (input.Contains("SILENT")) return 0;
        if (input.Contains("ARRAY")) { stdout.Write("[" + Result("\"status\":\"SUCCESS\",\"conversation_id\":\"" + conversationId + "\",\"response\":\"x\"").TrimEnd('\n') + "]"); return 0; }
        if (input.Contains("LOGONLY")) {
            stdout.Write("{\"event\":\"listening\",\"msg\":\"fake: listening on port 8080\"}\n{\"event\":\"result\",\"msg\":\"fake: no result object\"}\n");
            return 1;
        }
        // An exhausted quota as agy reports one: an AGY_ERROR line, an ERROR result and exit code 3.
        if (input.Contains("QUOTA")) {
            stderr.WriteLine("AGY_ERROR: {\"short_error\":\"quota exhausted\",\"status\":\"RESOURCE_EXHAUSTED\",\"retryable\":false,\"reason\":\"quota\"}");
            stdout.Write(Init(model) + Result("\"status\":\"ERROR\",\"conversation_id\":\"" + conversationId + "\",\"response\":\"\",\"error\":\"quota exhausted\",\"finished_reason\":\"error\""));
            return 3;
        }
        if (input.Contains("TIMEOUT")) {
            stdout.Write(Init(model) + Result("\"status\":\"ERROR\",\"conversation_id\":\"" + conversationId + "\",\"response\":\"partial answer\",\"finished_reason\":\"print_timeout\""));
            return 3;
        }
        // CUTOFF: part of an answer over two steps, with another process's log line in between, then an abnormal end
        // before any result.
        if (input.Contains("CUTOFF")) {
            stdout.Write(Init(model) + Step(0, "DONE", "user_input", "") + Piece(1, "ACTIVE", "partial one, ") +
                "{\"level\":\"info\",\"msg\":\"fake: a log line between the events\"}\n" + Piece(1, "ACTIVE", "partial two") +
                Piece(2, "ACTIVE", "second step"));
            return -1073741819;
        }
        if (input.Contains("NOTICE")) stderr.WriteLine("warning: fake notice");
        // Notices among other stderr lines, more than the report shows.
        if (input.Contains("NOISY"))
            foreach (string line in new[] { "debug: noise before", "warning: w1", "noise in between", "warning: w2", "warning: w3", "warning: w4", "warning: w5" }) stderr.WriteLine(line);
        // SPAWNTALK: other text around agy's lines on the same stdout. Before the result: a JSON line that is no event, an
        // earlier result event (agy's own line comes last, so that one counts), then text with no line end, which agy's
        // result line follows on the same line; that line itself starts with another key, as a later agy might write
        // it. After it: the child's two lines.
        if (input.Contains("SPAWNTALK")) {
            int self = Process.GetCurrentProcess().Id;
            using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, ReadyEvent(self))) {
                StartChild(GetStdHandle(-11).ToInt64() + " " + self);
                ready.WaitOne(10000);
            }
            stdout.Write(Init(model) + "{\"level\":\"info\",\"msg\":\"fake: a line before the result\"}\n" +
                Result("\"conversation_id\":\"early\",\"status\":\"EARLY\",\"response\":\"fake: an earlier result\"") +
                Step(0, "DONE", "user_input", ""));
        } else {
            if (input.Contains("SPAWN")) StartChild(null);
            stdout.Write(Init(model) + Step(0, "DONE", "user_input", ""));
        }
        // Runs still going when the wrapper fails or is stopped, or one that outlives the hard limit, each with a piece
        // of its answer streamed already.
        if (input.Contains("HANG") || input.Contains("SLEEP")) stdout.Write(Piece(1, "ACTIVE", "streamed before the wait"));
        if (input.Contains("HANG")) Thread.Sleep(600000);
        if (input.Contains("SLEEP")) Thread.Sleep(60000);

        string all = string.Join(" ", args);
        string response = "ARGS: " + all + " || PROMPT: " + input.Trim();
        // An answer that is only a date, which ConvertFrom-Json would turn into a date in local time.
        if (input.Contains("DATEONLY")) response = "2026-12-14T00:00:00+05:00";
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
        if (input.Contains("DENIED")) {
            response = ""; extra += ",\"denied_actions\":[{\"action\":\"write_file\",\"display_name\":\"Write File\"}]";
            stdout.Write(Refused(2, "write_file"));
        }
        // NOANSWER: something said first, then tool calls a deny rule refused, two that failed otherwise (one of them says
        // "Permission denied" without a deny rule, and has no tool_name), and no final answer.
        if (input.Contains("NOANSWER")) {
            response = "";
            stdout.Write(Piece(2, "ACTIVE", "I will write the file first.") + Piece(2, "DONE", "") + Refused(3, "write_file") +
                Refused(4, "write_file") + Refused(5, "run_command") + Failed(6, "read_file", true, "file does not exist") +
                Failed(7, "list_dir", false, "open C:\\x\\locked: Permission denied"));
        } else if (response.Length > 0) {
            int half = response.Length / 2;
            stdout.Write(Piece(2, "ACTIVE", response.Substring(0, half)) + Piece(2, "DONE", response.Substring(half)));
        }
        string argv = string.Join(",", args.Select(a => "\"" + Esc(a) + "\""));
        string lead = "";
        if (input.Contains("WRONGRESULT")) conversationId = Guid.NewGuid().ToString();
        if (input.Contains("SPAWNTALK")) { stdout.Write("fake: text with no line end, then "); lead = "\"seq\":9,"; }
        stdout.Write("{" + lead + "\"event\":\"result\",\"result\":{\"status\":\"SUCCESS\",\"conversation_id\":\"" + conversationId + "\",\"response\":\"" +
            Esc(response) + "\"" + extra + ",\"usage\":{\"input_tokens\":11,\"output_tokens\":22,\"thinking_tokens\":33},\"argv\":[" + argv +
            "],\"cwd\":\"" + Esc(Environment.CurrentDirectory) + "\",\"exe\":\"" + Esc(Assembly.GetEntryAssembly().Location) + "\",\"started\":" +
            started + ",\"reading\":" + reading + "}}\n");
        return 0;
    }
}

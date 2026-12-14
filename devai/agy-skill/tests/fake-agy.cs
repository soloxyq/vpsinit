using System; using System.IO; using System.Text;
class FakeAgy {
    static string Esc(string s) {
        var b = new StringBuilder();
        foreach (char c in s) {
            if (c == '\\') b.Append("\\\\"); else if (c == '"') b.Append("\\\"");
            else if (c < ' ') b.AppendFormat("\\u{0:x4}", (int)c); else b.Append(c);
        }
        return b.ToString();
    }
    static int Main(string[] args) {
        var utf8 = new UTF8Encoding(false);
        string input = new StreamReader(Console.OpenStandardInput(), utf8).ReadToEnd();
        var stdout = new StreamWriter(Console.OpenStandardOutput(), utf8); stdout.AutoFlush = true;
        string all = string.Join(" ", args);
        // Stands in for a run that is still going when the wrapper fails or is stopped.
        if (input.Contains("SLEEP")) System.Threading.Thread.Sleep(60000);
        if (all.Contains("--model fail")) { Console.Error.WriteLine("error: unknown model \"fail\""); Console.Error.WriteLine("see agy models"); return 1; }
        stdout.Write("{\"status\":\"SUCCESS\",\"conversation_id\":\"fake-conv\",\"response\":\"" + Esc("ARGS: " + all + " || PROMPT: " + input.Trim()) + "\"}");
        return 0;
    }
}
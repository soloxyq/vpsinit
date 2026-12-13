using System;
using System.Diagnostics;
using System.IO;
using System.Text;

namespace XqWinTun
{
    internal static class Program
    {
        private static string QuoteArg(string arg, bool forceQuotes = false)
        {
            if (!forceQuotes && arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '\"' }) == -1)
                return arg;

            var sb = new StringBuilder();
            sb.Append('\"');
            for (int i = 0; ; ++i)
            {
                int backslashes = 0;
                while (i < arg.Length && arg[i] == '\\')
                {
                    ++i;
                    ++backslashes;
                }
                if (i == arg.Length)
                {
                    sb.Append('\\', backslashes * 2);
                    break;
                }
                if (arg[i] == '\"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('\"');
                }
                else
                {
                    sb.Append('\\', backslashes);
                    sb.Append(arg[i]);
                }
            }
            sb.Append('\"');
            return sb.ToString();
        }

        private static string BatchCommand(string[] args, int start)
        {
            // cmd removes the outer quotes with /s /c. Protect each argument separately.
            var command = new StringBuilder("/d /v:off /s /c \"");
            for (int i = start; i < args.Length; ++i)
            {
                string arg = args[i];
                if (arg.IndexOfAny(new[] { '"', '\r', '\n', '\0' }) >= 0)
                    throw new ArgumentException("Batch files cannot safely accept embedded quotes or line breaks. Run the target executable directly.");
                if (i != start) command.Append(' ');
                bool quote = i == start || arg.IndexOfAny("&|<>^=,;()%!".ToCharArray()) >= 0;
                // Replace percent signs in a single expansion pass, including in the script path.
                command.Append(QuoteArg(arg, quote).Replace("%", "%XQ_TUN_PERCENT%"));
            }
            command.Append('"');
            if (command.Length > 8191)
                throw new ArgumentException("Batch command too long. Run the target executable directly.");
            return command.ToString();
        }

        private static string ResolveDefaultShell()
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
            return Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
        }

        private static int Main(string[] args)
        {
            // Keep parent anchor alive when Ctrl+C is pressed in interactive child tools.
            Console.CancelKeyPress += (sender, e) => { e.Cancel = true; };

            int start = (args.Length > 0 && args[0] == "--") ? 1 : 0;
            string fileName;
            string argString;

            if (args.Length <= start)
            {
                fileName = ResolveDefaultShell();
                argString = "-NoLogo";
            }
            else
            {
                fileName = args[start];
                var sb = new StringBuilder();
                for (int i = start + 1; i < args.Length; ++i)
                {
                    if (sb.Length > 0) sb.Append(' ');
                    sb.Append(QuoteArg(args[i]));
                }
                argString = sb.ToString();
            }

            var psi = new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = argString,
                UseShellExecute = false
            };
            psi.EnvironmentVariables["XQ_WINTUN_ACTIVE"] = "1";
            psi.EnvironmentVariables["XQ_WINTUN_ROOT_PID"] = Process.GetCurrentProcess().Id.ToString();

            try
            {
                string ext = Path.GetExtension(fileName);
                if (string.Equals(ext, ".cmd", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(ext, ".bat", StringComparison.OrdinalIgnoreCase))
                {
                    psi.FileName = Path.Combine(Environment.SystemDirectory, "cmd.exe");
                    psi.Arguments = BatchCommand(args, start);
                    psi.EnvironmentVariables["XQ_TUN_PERCENT"] = "%";
                }
                using (Process child = Process.Start(psi))
                {
                    if (child == null)
                    {
                        Console.Error.WriteLine("[xq-tun-run] Failed to start child process: " + fileName);
                        return 127;
                    }
                    child.WaitForExit();
                    return child.ExitCode;
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("[xq-tun-run] Error starting '" + fileName + "': " + ex.Message);
                return 126;
            }
        }
    }
}

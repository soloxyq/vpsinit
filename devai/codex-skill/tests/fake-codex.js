// Stands in for @openai/codex/bin/codex.js in run-fake-tests.ps1: logs what it received, then acts out FAKE_CODEX_MODE.
'use strict';
const fs = require('fs');
const { spawn } = require('child_process');

const args = process.argv.slice(2);
const stdin = fs.readFileSync(0, 'utf8');
const env = process.env;
const mode = env.FAKE_CODEX_FAIL_IF && stdin.includes(env.FAKE_CODEX_FAIL_IF) ? 'fail' : env.FAKE_CODEX_MODE || 'ok';
if (env.FAKE_CODEX_LOG) fs.writeFileSync(env.FAKE_CODEX_LOG, JSON.stringify({ args, stdin, cwd: process.cwd() }));
const emit = (event) => fs.writeSync(1, JSON.stringify(event) + '\n');
const at = args.indexOf('-o');
const answerFile = at >= 0 ? args[at + 1] : null;

emit({ type: 'thread.started', thread_id: '01aaaaaa-0000-7000-8000-000000000001' });
emit({ type: 'turn.started' });
if (mode === 'hang') {
  const child = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 600000)'], { stdio: 'ignore' });
  if (env.FAKE_CODEX_PIDFILE) fs.writeFileSync(env.FAKE_CODEX_PIDFILE, String(child.pid));
  setTimeout(() => {}, 600000);
} else if (mode === 'fail') {
  emit({ type: 'error', message: 'Reconnecting... 1/5' });
  emit({ type: 'turn.failed', error: { message: 'model overloaded' } });
  fs.writeSync(2, 'ERROR codex_core: request to https://example.invalid/v1/responses failed\n');
  process.exitCode = 1;
} else {
  emit({ type: 'item.completed', item: { id: 'item_0', type: 'command_execution', command: 'pwsh -Command Get-Content a', exit_code: 0, status: 'completed' } });
  emit({ type: 'item.completed', item: { id: 'item_1', type: 'command_execution', command: 'pwsh -Command bad', exit_code: 1, status: 'failed' } });
  if (mode === 'write') {
    fs.writeFileSync(env.FAKE_CODEX_TOUCH, 'x');
    emit({ type: 'item.completed', item: { id: 'item_2', type: 'file_change', changes: [{ path: env.FAKE_CODEX_TOUCH, kind: 'add' }], status: 'completed' } });
  }
  const answer = mode === 'schema' ? JSON.stringify({ verdict: 'ok', count: 2 })
    : mode === 'badjson' ? 'not json' : 'FAKE-ANSWER line one\nline two 中文';
  if (mode !== 'noanswer') {
    emit({ type: 'item.completed', item: { id: 'item_3', type: 'agent_message', text: answer } });
    if (answerFile && mode !== 'noofile') fs.writeFileSync(answerFile, answer);
  }
  emit({ type: 'turn.completed', usage: { input_tokens: 1000, cached_input_tokens: 600, output_tokens: 50, reasoning_output_tokens: 20 } });
}

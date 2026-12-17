// Stands in for @openai/codex/bin/codex.js in run-fake-tests.ps1: logs what it received, then acts out FAKE_CODEX_MODE.
'use strict';
const fs = require('fs');
const { spawn } = require('child_process');

const args = process.argv.slice(2);
const env = process.env;
const first = '01aaaaaa-0000-7000-8000-000000000001';
const second = '01aaaaaa-0000-7000-8000-000000000002';
if (args[0] === 'delete') {
  if (env.FAKE_CODEX_LOG) fs.appendFileSync(env.FAKE_CODEX_LOG + '.delete', args.join(' ') + '\n');
  if (args[1] !== '--force' || args.length !== 3) process.exit(2);
  if (env.FAKE_CODEX_MODE === 'deletefail' && args[2] === first) {
    fs.writeSync(2, 'session busy\n');
    process.exit(1);
  }
  if (env.FAKE_CODEX_MODE === 'checksaved') {
    const run = JSON.parse(fs.readFileSync(env.FAKE_CODEX_LOG, 'utf8'));
    const answer = run.args[run.args.indexOf('-o') + 1];
    const summary = JSON.parse(fs.readFileSync(answer.replace(/response\.md$/, 'summary.json'), 'utf8'));
    if (summary.thread_id !== args[2] || summary.answer !== fs.readFileSync(answer, 'utf8') ||
        !fs.readFileSync(answer.replace(/response\.md$/, 'events.jsonl'), 'utf8').includes('turn.completed')) process.exit(1);
  }
  fs.writeSync(1, 'Deleted session ' + args[2] + '.\n');
  process.exit(0);
}
const stdin = fs.readFileSync(0, 'utf8');
const failBrief = env.FAKE_CODEX_FAIL_IF && stdin.includes(env.FAKE_CODEX_FAIL_IF);
const mode = failBrief ? 'fail' : env.FAKE_CODEX_MODE || 'ok';
if (env.FAKE_CODEX_LOG) fs.writeFileSync(env.FAKE_CODEX_LOG, JSON.stringify({ args, stdin, cwd: process.cwd() }));
const emit = (event) => fs.writeSync(1, JSON.stringify(event) + '\n');
const at = args.indexOf('-o');
const answerFile = at >= 0 ? args[at + 1] : null;

if ((mode === 'missing' || mode === 'newtail') && args[1] === 'resume') {
  const tail = mode === 'missing' ? ' (code -32600)' : '. Check the session history.';
  fs.writeSync(2, 'Error: thread/resume: thread/resume failed: no rollout found for thread id ' + args[2] + tail + '\n');
  process.exit(1);
}
if (mode === 'startup') {
  fs.writeSync(2, 'Error: could not load config\n');
  process.exit(1);
}
emit({ type: 'thread.started', thread_id: args[1] === 'resume' ? args[2] : failBrief ? second : first });
emit({ type: 'turn.started' });
if (mode === 'hang') {
  const child = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 600000)'], { stdio: 'ignore' });
  if (env.FAKE_CODEX_PIDFILE) fs.writeFileSync(env.FAKE_CODEX_PIDFILE, String(child.pid));
  setTimeout(() => {}, 600000);
} else if (mode === 'subagent') {
  // Names the resumed session itself: only the missing "thread/resume" tells this line from a failed resume.
  fs.writeSync(2, 'Error: failed to load model context for a sub-agent: no rollout found for thread id ' + args[2] + '\n');
  process.exitCode = 1;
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

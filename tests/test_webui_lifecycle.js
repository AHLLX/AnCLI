const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../src/module/webroot/index.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const lifecycle = script.slice(script.indexOf('const TASK_WAIT_MS'), script.indexOf('// 2026-11-13: Keep task history'));
const recovery = script.slice(script.indexOf('async function restoreTasks'), script.indexOf('// Launch a declared service'));
const tabs = script.slice(script.indexOf('async function archiveAndCloseTask'), script.indexOf('async function selectTask'));
const quote = script.slice(script.indexOf('function shQuote'), script.indexOf('async function dshPortInUse'));

function page(execCmd, { realTime = false } = {}) {
  let now = 1794850000000;
  const DateStub = { now: () => now };
  const context = vm.createContext({
    Date: realTime ? Date : DateStub, TextEncoder, setTimeout, clearTimeout, execCmd,
    TASK_POLL_MS: realTime ? 15 : 450, BRIDGE_COMMAND_TIMEOUT_MS: 20000,
    sleep: realTime ? ms => new Promise(resolve => setTimeout(resolve, ms)) : async ms => { now += ms; },
    strip: value => value, appendTaskOutput(task, value) { (task.output ||= []).push(value); },
    visibleTaskOutput: (_, value) => value, uiText: key => key, toast() {},
    renderTaskTabs() {}, renderApps() {}, clearLogView() {}, appendLogRow() {}, selectTask() {},
    expandedAppLogs: new Set(), currentApps: [], taskTabs: new Map(), activeTaskId: 'session', logFollow: true,
  });
  const code = realTime ? lifecycle.replace('/data/local/tmp/ancli/.webui_', './.webui_') : lifecycle;
  vm.runInContext(code + recovery + tabs + quote, context);
  return context;
}

function result(stdout = '', code = 0) {
  return { stdout, stderr: '', code };
}

test('timeout retains the task across close, refresh and attempts to start another mutation', async () => {
  let record;
  let exit = 'pending';
  let launches = 0;
  const ctx = page(async command => {
    if (command.includes('boot_time=')) return result('boot-a\t\n' + (record ? exit + '\t' + JSON.stringify(record) + '\n' : '') + '__ANCLI_TASKS_END__\n');
    if (command.includes('nohup')) {
      launches++;
      record = { ...Array.from(ctx.taskTabs.values()).at(-1), bootId: 'boot-a' };
      return result();
    }
    assert.match(command, /echo pending/);
    return result(exit + '\n\n__ANCLI_POLL_END__');
  });
  const task = await ctx.runBackground('ancli repair', '', { timeoutMs: 1000 });
  assert.equal(task.status, 'unknown');
  await ctx.closeTask(task.id);
  assert.equal(ctx.taskTabs.has(task.id), true);
  assert.equal((await ctx.runBackground('ancli reset --yes')).status, 'blocked');
  assert.equal(launches, 1);
  ctx.taskTabs.clear(); // Reopening WebUI reconstructs the guard from disk.
  await ctx.restoreTasks();
  assert.equal(ctx.taskTabs.get(task.id).status, 'unknown');
  exit = '0';
  await ctx.restoreTasks();
  assert.equal(ctx.taskTabs.get(task.id).status, 'done');
  assert.equal((await ctx.runBackground('ancli repair')).status, 'done');
  assert.equal(launches, 2);
});

test('communication failures stop polling and a lost launch reply is never replayed', async () => {
  let polls = 0;
  let loseLaunch = false;
  const ctx = page(async (command, _, retryHttp) => {
    if (command.includes('boot_time=')) return result('boot-a\t\n__ANCLI_TASKS_END__\n');
    if (command.includes('nohup')) {
      assert.equal(retryHttp, false);
      if (loseLaunch) throw new Error('callback lost');
      return result();
    }
    polls++;
    throw new Error('connection lost');
  });
  const first = await ctx.runBackground('ancli repair');
  assert.equal(first.status, 'unknown');
  assert.equal(polls, 3);
  ctx.taskTabs.clear();
  loseLaunch = true;
  const second = await ctx.runBackground('ancli repair');
  assert.equal(second.status, 'unknown');
  assert.equal(polls, 3);
});

test('a new boot resolves interrupted tasks without inventing an exit code', async () => {
  const id = '1794850000000_123';
  const logFile = '/data/local/tmp/ancli/.webui_' + id + '.log';
  const meta = { id, command: 'ancli repair', logFile, bootId: 'old-boot' };
  const ctx = page(async () => result('new-boot\t\npending\t' + JSON.stringify(meta) + '\n__ANCLI_TASKS_END__\n'));
  await ctx.restoreTasks();
  assert.equal(ctx.taskTabs.get(id).status, 'failed');
  assert.equal(ctx.taskTabs.get(id).interrupted, true);
});

test('empty history works when the bridge strips trailing whitespace; incomplete history blocks mutations', async () => {
  let response = 'boot-a\t123\n__ANCLI_TASKS_END__';
  let launched = 0;
  const ctx = page(async command => {
    if (command.includes('boot_time=')) return result(response);
    if (command.includes('nohup')) { launched++; return result(); }
    return result('0\n\n__ANCLI_POLL_END__');
  });
  assert.equal((await ctx.runBackground('ancli install codex-cli')).status, 'done');
  assert.equal(launched, 1);
  ctx.taskTabs.clear();
  response = 'boot-a\t123'; // A successful but truncated bridge response.
  assert.equal((await ctx.runBackground('ancli repair')).status, 'blocked');
  assert.equal(launched, 1);
});

test('an expired command in the bridge queue is not dispatched when an earlier command completes', async () => {
  let now = 0;
  let finishEarlier;
  const dispatched = [];
  const context = vm.createContext({
    Date: { now: () => now }, setTimeout, clearTimeout,
    execCmdDirect(command) {
      dispatched.push(command);
      if (command === 'earlier') return new Promise(resolve => { finishEarlier = resolve; });
      return Promise.resolve(result());
    },
  });
  const queueCode = script.slice(script.indexOf('let bridgeExecTail'), script.indexOf('const sh = execCmd;'));
  const directStart = queueCode.indexOf('async function execCmdDirect');
  const directEnd = queueCode.indexOf('function execCmd(cmd');
  vm.runInContext(queueCode.slice(0, directStart) + queueCode.slice(directEnd), context);
  const earlier = context.execCmd('earlier');
  const expired = context.execCmd('must not dispatch', 1);
  const rejection = assert.rejects(expired, /超时/);
  await Promise.resolve();
  now = 2;
  finishEarlier(result());
  await earlier;
  await rejection;
  await context.execCmd('refresh');
  assert.deepEqual(dispatched, ['earlier', 'refresh']);
});

const bash = process.platform === 'win32'
  ? path.join(process.env.ProgramFiles || 'C:/Program Files', 'Git/bin/bash.exe')
  : '/bin/bash';

test('real shell publishes metadata and preserves exit codes, percent signs and compound command output', { skip: !fs.existsSync(bash) }, async () => {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'ancli-webui-'));
  function shell(command) {
    return new Promise((resolve, reject) => {
      const child = spawn(bash, ['-s'], { cwd });
      let stdout = '', stderr = '';
      child.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk; });
      child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
      child.on('error', reject);
      child.on('close', code => resolve({ code, stdout, stderr }));
      child.stdin.end(command + '\n');
    });
  }
  try {
    const ctx = page(shell, { realTime: true });
    const good = await ctx.runBackground("if true; then printf '%s\\n' '100% ready'; fi", '', { timeoutMs: 8000 });
    assert.equal(good.status, 'done');
    assert.match(good.output.join(''), /100% ready/);
    const meta = JSON.parse(fs.readFileSync(path.join(cwd, path.basename(good.metaFile)), 'utf8'));
    assert.equal(meta.command, good.command);
    const bad = await ctx.runBackground('if true; then exit 7; fi', '', { timeoutMs: 8000 });
    assert.equal(bad.status, 'failed');
    assert.equal(fs.readFileSync(path.join(cwd, path.basename(bad.exitFile)), 'utf8').trim(), '7');
    ctx.taskTabs.clear();
    await ctx.restoreTasks();
    assert.equal(ctx.taskTabs.get(good.id).status, 'done');
    assert.equal(ctx.taskTabs.get(bad.id).status, 'failed');
  } finally {
    for (const file of fs.readdirSync(cwd)) fs.unlinkSync(path.join(cwd, file));
    fs.rmdirSync(cwd);
  }
});

test('uninstall runner retains active log and schedules cleanup only after success', async () => {
  const { spawnSync } = require('node:child_process');
  const bash = process.platform === 'win32' ? 'C:/Program Files/Git/bin/bash.exe' : '/bin/bash';
  let launch = '';
  const ctx = page(async command => {
    if (command.includes('boot_time=')) return result('boot-a\t1234567890\n__ANCLI_TASKS_END__\n');
    if (command.includes('ANCLI_UNINSTALL_LOG=')) { launch = command; return result(); }
    if (command.includes('echo pending')) return result('0\n\n__ANCLI_POLL_END__');
    throw new Error('unexpected command: ' + command);
  });
  const task = await ctx.runBackground('( echo uninstall )', '', {moduleUninstall: true, timeoutMs: 2000});
  assert.equal(task.status, 'done');
  assert.match(launch, /ANCLI_UNINSTALL_LOG=/);
  assert.match(launch, /sleep 60/);
  assert.match(launch, /\$rc/);
  const syntax = spawnSync(bash, ['-n', '-c', launch], {encoding: 'utf8'});
  assert.equal(syntax.status, 0, syntax.stderr);
});

test('single and batch close retain tasks whose archive failed', async () => {
  let failed = true;
  const ctx = page(async command => {
    assert.match(command, /archive-tasks .* && rm -f /);
    assert.match(command, /\.log\.pid/);
    return result('', failed && command.includes('2_2.log') ? 1 : 0);
  });
  ctx.refreshLogHistory = async () => {};
  for (const id of ['1_1', '2_2']) {
    const logFile = id + '.log';
    ctx.taskTabs.set(id, { id, status: 'failed', logFile, metaFile: logFile + '.meta', exitFile: logFile + '.exit' });
  }
  await ctx.closeTask('2_2');
  assert.equal(ctx.taskTabs.size, 2);
  assert.equal(await ctx.closeAllCompletedTasks(), false);
  assert.deepEqual([...ctx.taskTabs.keys()], ['2_2']);
  failed = false;
  await ctx.closeTask('2_2');
  assert.equal(ctx.taskTabs.size, 0);
});

test('DSH refresh verifies the session, log and HTTP, stale stop preserves a replacement', async () => {
  let id = '', http = '403', stop = '', reads = 0;
  const ctx = vm.createContext({
    currentApps: [{id:'dsh',installed:true}], uiLang:'en', TASK_LOG_DIR:'/tmp/.webui_',
    uiText: key => key, renderApps() {}, toast() {}, logLine() {}, strip: s => s,
    execCmd: async cmd => {
      if (cmd.endsWith('control.sh status')) return result(id, id ? 0 : 1);
      if (cmd.includes('/proc/net/tcp')) return result();
      if (cmd.includes('curl --noproxy')) return result(http);
      if (cmd.startsWith('if [ -s ')) {
        reads++;
        assert.ok(cmd.includes('/tmp/.webui_' + id + '.log'));
        return result('http://127.0.0.1:3080/?token=fixture');
      }
      if (cmd.includes('nohup')) { stop = cmd; id = '2_2'; return result(); }
      if (cmd.includes('printf pending')) return result('1');
      if (cmd.startsWith('cat ')) return result('DSH session changed');
      throw Error('unexpected command');
    }
  });
  vm.runInContext(script.slice(script.indexOf('let dshBackendState'), script.indexOf('// ---------- 数据')) +
    script.slice(script.indexOf('async function doLaunch'), script.indexOf('async function copyCommand')), ctx);
  assert.equal((await ctx.probeDshBackend()).state, 'occupied');
  assert.equal(reads, 0);
  id = '1_1';
  http = '500';
  assert.equal((await ctx.probeDshBackend()).state, 'unresponsive');
  http = '403';
  await ctx.refreshDshBackendState();
  assert.equal(vm.runInContext('dshBackendState', ctx), 'running');
  await ctx.doDshBackendAction('restart');
  assert.match(stop, /control\.sh stop 1_1;/);
  assert.equal(vm.runInContext('dshSessionId', ctx), '2_2');
  assert.equal(vm.runInContext('dshBackendState', ctx), 'running');
  await assert.rejects(ctx.probeDshBackend('1_1'), /dshChanged/);
});

test('generic DSH launch serializes double clicks and restart follows a new session', async () => {
  let id = '', starts = 0, stops = 0, opens = 0;
  const ctx = vm.createContext({
    currentApps: [{id:'dsh',installed:true}], uiLang:'en', TASK_LOG_DIR:'/tmp/.webui_',
    uiText: key => key, renderApps() {}, toast() {}, logLine() {}, strip: s => s,
    execCmd: async cmd => {
      if (cmd.endsWith('control.sh status')) return result(id, id ? 0 : 1);
      if (cmd.includes('/proc/net/tcp')) return result('', id ? 0 : 1);
      if (cmd.includes('control.sh start ')) {
        id = cmd.match(/start (\d+_\d+)/)[1];
        starts++;
        return result();
      }
      if (cmd.includes('curl --noproxy')) return result('403');
      if (cmd.startsWith('if [ -s ')) return result('http://127.0.0.1:3080/?token=fixture');
      if (cmd.includes('control.sh stop ')) {
        assert.ok(cmd.includes('stop ' + id + ';'));
        id = '';
        stops++;
        return result();
      }
      if (cmd.includes('printf pending')) return result('0');
      if (cmd.includes('am start')) { opens++; return result(); }
      if (cmd.startsWith('cat ') || cmd.startsWith('rm -f ')) return result();
      throw Error('unexpected command');
    }
  });
  vm.runInContext(script.slice(script.indexOf('let dshBackendState'), script.indexOf('// ---------- 数据')) +
    script.slice(script.indexOf('async function doLaunch'), script.indexOf('async function copyCommand')), ctx);
  await Promise.all([ctx.doLaunch('dsh'), ctx.doDshBackendAction('start')]);
  assert.equal(starts, 1);
  assert.equal(vm.runInContext('dshBackendState', ctx), 'running');
  await ctx.doDshBackendAction('restart');
  assert.deepEqual([starts, stops], [2, 1]);
  await ctx.doLaunch('dsh');
  assert.equal(opens, 1);
  id = '';
  await ctx.doDshBackendAction('open');
  assert.equal(opens, 1);
  assert.equal(vm.runInContext('dshBackendState', ctx), 'stopped');
});

test('check launches with completed history and renders real terminal tabs', async () => {
  const old = { id: '1798496175779_55116', command: 'ancli check', logFile: '/data/local/tmp/ancli/.webui_1798496175779_55116.log' };
  let launches = 0;
  const ctx = page(async command => {
    if (command.includes('boot_time=')) return result('boot-a\t1\n0\t' + JSON.stringify(old) + '\n__ANCLI_TASKS_END__\n');
    if (command.includes('nohup')) { launches++; return result(); }
    return result('0\n\n__ANCLI_POLL_END__');
  });
  const element = () => ({ setAttribute() {}, appendChild() {} });
  Object.assign(ctx, {
    document: { createElement: element, getElementById: element },
    getSortedTasks: () => [...ctx.taskTabs.values()], activeLogSource: 'all', uiLang: 'zh',
    renderLogSources() {}, renderSettingsHistory() {}, renderTaskFeedback() {},
    taskSourceInfo: () => ({ kind: 'module' }), taskReadableLabel: () => 'check',
    formatTaskShortTime: () => '', sourceIconMarkup: () => '', esc: String,
  });
  vm.runInContext(script.slice(script.indexOf('function renderTaskTabs()'), script.indexOf('async function archiveAndCloseTask')), ctx);
  await ctx.restoreTasks();
  assert.equal(ctx.taskTabs.get(old.id).status, 'done');
  const task = await ctx.runBackground('ancli check');
  assert.equal(launches, 1);
  assert.equal(task.status, 'done');
});

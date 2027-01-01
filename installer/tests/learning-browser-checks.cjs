const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const html = fs.readFileSync(path.join(__dirname, '../src/learning/bootstrap.htm'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
let count = 0;
function check(fn) { fn(); count++; }
function run(mode = 'hotplug', options = {}) {
  const files = {'/proc/sys/kernel/hotplug': options.helper || '/sbin/stbhotplug\n', ...options.files};
  const fds = {}, reports = [], calls = [], changes = [], timers = [], intervals = [];
  const elements = {status: {}, hint: {}, testNetworkIframe: {style: {}}};
  let fd = 0, acknowledged = false;
  const ctx = {
    document: {getElementById: id => elements[id]},
    setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout() {},
    setInterval: fn => { intervals.push(fn); return intervals.length; }, clearInterval() {},
    XMLHttpRequest: function () {
      this.open = () => {}; this.setRequestHeader = () => {};
      this.send = body => reports.push(JSON.parse(body));
    },
    AVPlayer: function () { return {
      Ag_textFile_open(p) { if (!(p in files) && p !== '/proc/1/root/usb' && p !== '/proc/1/root/block') return -1; fds[++fd] = {p, offset: 0}; return fd; },
      Ag_textFile_read(n, size) { const f = fds[n]; const s = (files[f.p] || '').slice(f.offset, f.offset + size); f.offset += s.length; return s || 0; },
      Ag_textFile_remove(p) { changes.push(p); delete files[p]; },
      Ag_textFile_write(n, s) { const f = fds[n]; changes.push(f.p); if (options.failArm && f.p === '/proc/sys/kernel/hotplug' && s === '/bin/sh\n') return -1; if (f.p === '/proc/sys/kernel/hotplug') files[f.p] = s; else files[f.p] = (files[f.p] || '') + s; return s.length; },
      Ag_textFile_close() {},
      Ag_file_ioctl(...args) { calls.push(args); }
    }; }
  };
  ctx.window = ctx;
  ctx.parent = {clearSuiLoadAttemptTimeout() { acknowledged = true; }, document: ctx.document, postMessage() {}};
  if (options.noBridge) delete ctx.AVPlayer;
  vm.runInNewContext(script.replace('{{MODE}}', mode).replace('{{TOKEN}}', 'unit-test-token'), ctx);
  return {ctx, files, reports, calls, changes, timers, intervals, acknowledged};
}
let r = run();
check(() => assert(r.acknowledged));
check(() => assert.equal(r.files['/proc/sys/kernel/hotplug'], '/bin/sh\n'));
check(() => assert(r.reports.some(x => x.stage === 'armed')));
check(() => assert(r.files['/proc/1/root/usb'].includes('/sbin/telnetd -p 2323 -l /bin/sh')));
check(() => { r.timers[0](); assert.equal(r.files['/proc/sys/kernel/hotplug'], '/sbin/stbhotplug\n'); });
check(() => assert(r.changes.every(p => p.startsWith('/proc/'))));
r = run('hotplug', {failArm: true});
check(() => assert.equal(r.files['/proc/sys/kernel/hotplug'], '/sbin/stbhotplug\n'));
check(() => assert(r.reports.some(x => x.stage === 'error')));
r = run('hotplug', {helper: '/custom/helper\n'});
check(() => assert.equal(r.changes.length, 0));
r = run('hotplug', {files: {'/proc/1/root/usb': 'existing contents'}});
check(() => assert.equal(r.files['/proc/1/root/usb'], 'existing contents'));
check(() => assert(!r.reports.some(x => x.stage === 'armed')));
r = run();
r.files['/proc/sys/kernel/hotplug'] = '/sbin/stbhotplug\n'; r.intervals[0]();
check(() => assert(r.reports.some(x => x.stage === 'triggered')));
r = run('direct');
check(() => assert.equal(r.calls.length, 3));
check(() => assert.equal(r.changes.length, 0));
r = run('hotplug', {noBridge: true});
check(() => assert(r.reports.some(x => x.stage === 'error')));
console.log(`PASS: ${count} browser checks (mock native bridge; no device operations).`);

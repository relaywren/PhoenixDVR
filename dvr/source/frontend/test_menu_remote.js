// Web remote presses (GET /api/remote) act like the box's remote; the pairing code shows on screen.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
class Element {
    constructor() { this.children = []; this.style = {}; this.className = ''; this.textContent = ''; }
    get firstChild() { return this.children[0]; }
    get childNodes() { return this.children; }
    appendChild(child) { this.children.push(child); }
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
    addEventListener() {}
}
const elements = new Map();
const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
element('brand').appendChild(new Element());
const timers = [], sent = [], responses = [];
let remote = [];
const state = { revision: 1, page: 'home', title: 'PHOENIX', rows: ['Live TV', 'Recordings'], selected: 0,
    item: 'live', status: '1 of 2', playback: false, clock: '12:00' };
class Request {
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader() {}
    send(body) {
        let reply = state;
        if (this.url === '/api/remote') { reply = { keys: remote }; remote = []; }
        else if (this.method === 'POST') {
            sent.push([this.url, JSON.parse(body)]);
            if (this.url === '/api/command') { state.revision++; }
        }
        const complete = () => {
            this.status = 200; this.readyState = 4; this.responseText = JSON.stringify(reply); this.onreadystatechange();
        };
        if (this.method === 'POST') { responses.push(complete); }
        else { complete(); }
    }
}
const source = [...fs.readFileSync(path.join(__dirname, 'menu.html'), 'utf8').matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match => match[1]).join('\n');
const browserWindow = { setInterval() {}, setTimeout: (cb, ms) => { timers.push({ cb, ms }); return timers.length; }, clearTimeout() {},
    PHOENIX_ART: { pages: {'home:live':'/theme/images/tv.png'}, titles:{home:'/theme/images/main.png'} } };
vm.runInNewContext(source, { document: { getElementById: element, createElement: () => new Element(),
    createTextNode: text => ({ textContent: text }),
    body: new Element(), documentElement: new Element(), addEventListener() {} },
    window: browserWindow,
    XMLHttpRequest: Request, Date, console });
assert.equal(element('metaArt').src, '/theme/images/tv.png');
assert.equal(element('brand').firstChild.src, '/theme/images/main.png');
const poll = timers.find(t => t.ms === 500);
assert.ok(poll, 'the page starts polling for web remote presses');
function drainUntil(done) {
    for (let n = 0; n < 100 && !done(); n++) {
        const response = responses.shift();
        const task = timers.find(t => !t.ran && (t.ms === 0 || t.ms === 50));
        if (task) { task.ran = true; task.cb(); }
        // Hold replies back for one turn to exercise the in-flight request guard.
        if (response) { response(); }
    }
    assert.ok(done(), 'queued remote presses finish in order');
    while (responses.length) { responses.shift()(); }
}

remote = ['DOWN', 'OK', 'D5', 'MENU', 'GUIDE', 'POWER'];
poll.cb();
drainUntil(() => sent.length === 5);
const posted = sent.map(([url, body]) => url + ' ' + (body.command || ''));
assert.deepEqual(posted, ['/api/command DOWN', '/api/command OK', '/api/menu-key ', '/api/guide-key ', '/api/power ']);
assert.deepEqual(sent.filter(([url]) => url === '/api/command').map(([, body]) => body.revision), [1, 2]);
assert.ok(timers.some(t => t.ms === 50), 'later presses wait while the previous request is in flight');
assert.ok(!sent.some(([url]) => url === '/api/key'), 'web presses are not logged as remote discovery keys');
assert.ok(timers.some(t => t.ms === 0 && t !== poll), 'the page asks again straight away');

// Pairing code: shown while the view carries it, hidden when it goes.
state.pairing = { code: '123456', seconds: 120 };
sent.length = 0;
remote = ['UP'];
poll.cb();
drainUntil(() => sent.length === 1);
assert.equal(element('pairCode').textContent, '123456');
assert.equal(element('pair').className, 'show');
delete state.pairing;
remote = ['UP'];
sent.length = 0;
poll.cb();
drainUntil(() => sent.length === 1);
assert.equal(element('pair').className, '');

// The merged live-pause controls also work through the web remote.
state.playback = true;
state.playing = { live: true, source: 'tuner', mode: 'frozen', player: { state: 2, pos: 10000 } };
sent.length = 0;
remote = ['UP'];
poll.cb();
drainUntil(() => sent.length === 1); // the returned view now carries the frozen live picture
for (const [key, action] of [['PLAY', 'play'], ['LEFT', 'left']]) {
    sent.length = 0;
    remote = [key];
    poll.cb();
    drainUntil(() => sent.length === 1);
    assert.equal(sent[0][0], '/api/live-pause');
    assert.equal(sent[0][1].action, action);
}
state.playing.mode = 'relay';
sent.length = 0;
remote = ['LEFT'];
poll.cb();
drainUntil(() => sent.length === 1);
assert.equal(sent[0][0], '/api/live-pause');
assert.equal(sent[0][1].action, 'left');
// LIVE is authoritative, not inferred merely from a short numerical delay.
function drawLive(player, atLive) {
    state.playing = { live:true, mode:'buffer', source:'mapped', buffer:100, buffer_from:0,
        at_live:atLive, player };
    sent.length=0;remote=['MENU'];poll.cb();drainUntil(()=>sent.length===1);
}
drawLive({state:1,rate:1000,pos:97000},true);
assert.equal(element('osdState').textContent,'LIVE');
assert.equal(element('osdTime').textContent,'LIVE');
drawLive({state:2,rate:0,pos:97000},false);
assert.ok(element('osdState').textContent.includes('Paused'));
assert.notEqual(element('osdTime').textContent,'LIVE');
drawLive({state:2,rate:0,pos:97000,buffering:1},false);
assert.equal(element('osdState').textContent,'Buffering');
drawLive({state:1,rate:-5000,pos:40000},false);
assert.ok(element('osdState').textContent.includes('x5'));
sent.length=0;remote=['PAUSE','PLAY','LEFT','RIGHT','STOP'];poll.cb();
drainUntil(()=>sent.length===5);
assert.deepEqual(sent.map(([url,body])=>[url,body.key]),
    ['PAUSE','PLAY','LEFT','RIGHT','STOP'].map(key=>['/api/player-key',key]));
console.log('Web remote presses, pairing and live states passed.');

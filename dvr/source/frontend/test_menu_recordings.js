// Exercise the shipped menu's schedule keys and option popup with host-side DOM mocks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
class Element {
    constructor() { this.children = []; this.style = {}; this.className = ''; this.textContent = ''; }
    get firstChild() { return this.children[0]; }
    appendChild(child) { this.children.push(child); child.parentNode = this; }
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
    addEventListener() {}
}
const elements = new Map();
const element = id => {
    if (!elements.has(id)) { elements.set(id, new Element()); }
    return elements.get(id);
};
let keydown;
const requests = [], intervals = [];
let state = { revision: 7, page: 'scheduled', title: 'SCHEDULED RECORDINGS', rows: ['Show'],
    schedule_tabs: ['Upcoming Recordings', 'Series Recordings'], schedule_tab: 0,
    selected: 0, status: '1 of 1', playback: false, clock: '12:00' };
class Request {
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader() {}
    send(body) {
        requests.push({ method: this.method, url: this.url, body: body && JSON.parse(body) });
        this.status = 200; this.readyState = 4; this.responseText = JSON.stringify(state);
        this.onreadystatechange();
    }
}
const html = fs.readFileSync(path.join(__dirname, 'menu.html'), 'utf8');
element('brand').appendChild(new Element());
const source = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]).join('\n');
const document = { getElementById: element, createElement: () => new Element(),
    createTextNode: text => ({ textContent: text }), body: new Element(), documentElement: new Element(),
    addEventListener: (event, callback) => { if (event === 'keydown') { keydown = callback; } } };
vm.runInNewContext(source, { document, window: { setInterval: (cb, delay) => intervals.push({ cb, delay }), setTimeout: () => 1, clearTimeout() {} },
    XMLHttpRequest: Request, Date, console });
const press = (keyCode, repeat = false) => keydown({ keyCode, repeat, preventDefault() {} });
const poll = () => intervals.find(i => i.delay === 3000).cb();
assert.match(element('hints').children.map(c => c.textContent).join(' '), /Edit.*Delete/);
assert.equal(element('scheduleTabs').children[0].className, 'active');
assert.equal(element('scheduleTabs').children[1].textContent, 'Series Recordings');
press(39);
assert.equal(requests.at(-1).body.command, 'RIGHT');
state = { ...state, revision: 8, schedule_tab: 1, rows: ['Show name'] };
poll();
assert.equal(element('scheduleTabs').children[1].className, 'active');
press(403);
assert.equal(requests.at(-1).url, '/api/delete-key');
assert.equal(requests.at(-1).body.revision, 8);
const before = requests.filter(r => r.url === '/api/delete-key').length;
press(403, true);
assert.equal(requests.filter(r => r.url === '/api/delete-key').length, before);
press(13);
assert.equal(requests.at(-1).url, '/api/command');
assert.equal(requests.at(-1).body.command, 'OK');
state = { ...state, revision: 9, page: 'recording-choice', title: 'Episode settings',
    rows: ['Record all episodes', 'Record new episodes only', 'Cancel'],
    status: 'New episodes depend on new/repeat flags in the EPG.', choice_position: 2, choice_count: 3, selected: 1 };
poll();
assert.match(document.body.className, /recording-selector/);
assert.match(element('subtitle').textContent, /2 of 3/);
assert.match(element('choiceNote').textContent, /new\/repeat/);
assert.equal(element('list').children[1].className, 'sel');
press(27);
assert.equal(requests.at(-1).body.command, 'BACK');
state = { ...state, revision: 10, page: 'settings' };
poll();
assert.doesNotMatch(document.body.className, /recording-selector/);
state = { ...state, revision: 11, page: 'scheduled', playback: true, overlay: true };
poll(); press(403);
assert.equal(requests.at(-1).url, '/api/delete-key');
state = { ...state, revision: 12, page: 'setup', playback: false, overlay: false,
    setup: { state: 'epg-choice', stage: 'choice', heading: 'Programme guide',
        message: 'Should I enable an XMLTV feed?', choices: ['Enable XMLTV', 'Use only the over the air guide'],
        selected: 1, position: 2, count: 2, button: 'OK' } };
intervals.find(i => i.delay === 1000).cb();
assert.equal(element('setupChoices').children[1].className, 'selected');
assert.equal(element('setupChoices').children[0].textContent, 'Enable XMLTV');
assert.equal(element('scheduleTabs').style.display, 'none');
press(38);
assert.equal(requests.at(-1).body.command, 'UP');
console.log('Schedule edit/delete keys, repeat guard, live overlay and option popup passed.');

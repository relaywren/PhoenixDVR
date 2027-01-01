// Run with node: exercise the shipped menu's polling/rendering without key input.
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
const intervals = [];
let state = { revision: 1, page: 'updates', title: 'PHOENIX UPDATES', rows: ['Back'],
    selected: 0, status: 'Checking GitHub for updates... 0s. You can press Back.',
    update_busy: true, playback: false, clock: '12:00' };
let requests = 0;
class Request {
    open(method, url) { assert.equal(method, 'GET'); assert.equal(url, '/api/view'); }
    send() {
        requests++;
        this.status = 200; this.readyState = 4; this.responseText = JSON.stringify(state);
        this.onreadystatechange();
    }
}
const html = fs.readFileSync(path.join(__dirname, 'menu.html'), 'utf8');
element('brand').appendChild(new Element());
const source = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]).join('\n');
vm.runInNewContext(source, {
    document: { getElementById: element, createElement: () => new Element(),
        body: new Element(), documentElement: new Element(), addEventListener() {} },
    window: { setInterval: (callback, delay) => intervals.push({ callback, delay }), setTimeout: () => 1, clearTimeout() {} },
    XMLHttpRequest: Request, Date, console
});
assert.equal(element('metaStatus').className, 'working');
assert.equal(element('subtitle').textContent, 'Please wait...');
const fast = intervals.find(interval => interval.delay === 1000).callback;
const slow = intervals.find(interval => interval.delay === 3000).callback;
state.status = 'GitHub is taking longer to respond... 9s. You can press Back.';
fast();
assert.match(element('metaStatus').textContent, /9s/);
assert.equal(state.revision, 1); // Completion must render without a controller revision change.
state = { ...state, update_busy: false, status: 'No newer standalone update package found.',
    rows: ['Check again', 'Back'] };
fast();
assert.match(element('metaStatus').textContent, /No newer/);
assert.equal(element('metaStatus').className, '');
assert.equal(element('list').children[0].children[0].textContent, 'Check again');
const before = requests;
slow();
assert.equal(requests, before); // Only the fast poll runs on updates.
state = { ...state, update_busy: true, status: 'Downloading update: 50%' };
fast();
assert.match(element('metaStatus').textContent, /50%/);
state = { ...state, update_busy: false, status: 'GitHub did not respond in time. Check again.' };
fast();
assert.match(element('metaStatus').textContent, /did not respond/);
assert.equal(element('metaStatus').className, '');
state = { ...state, page: 'timeshift-custom', title: 'CUSTOM BUFFER SIZE',
    rows: ['Save buffer size: 5 GB'], status: 'Maximum: 5 GB.' };
fast();
state = { ...state, rows: ['Save buffer size: 3 GB'], status: 'Maximum: 3 GB.' };
slow(); // Available space can change without a key/revision change.
assert.equal(element('list').children[0].children[0].textContent, 'Save buffer size: 3 GB');
assert.equal(element('metaStatus').textContent, 'Maximum: 3 GB.');
console.log('Update progress/results and timeshift free-space refresh polling passed.');

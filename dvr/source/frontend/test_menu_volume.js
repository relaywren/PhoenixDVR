// Exercise volume feedback without treating direct-live audio status as a playback position.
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
const element = id => {
    if (!elements.has(id)) { elements.set(id, new Element()); }
    return elements.get(id);
};
let now = Date.now();
class Clock extends Date { static now() { return now; } }
let state = { revision: 1, page: 'home', title: 'Home', rows: [], selected: 0, status: '',
    clock: '12:00', playback: true, playing: { live: true, source: 'tuner', mode: 'relay', buffer: 60,
        player: null, volume: { vol: 20, mute: 0, vtick: 0 } } };
class Request {
    open() {}
    send() {
        this.status = 200; this.readyState = 4; this.responseText = JSON.stringify(state);
        this.onreadystatechange();
    }
}
const intervals = [];
const source = [...fs.readFileSync(path.join(__dirname, 'menu.html'), 'utf8')
    .matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]).join('\n');
vm.runInNewContext(source, {
    document: { getElementById: element, createElement: () => new Element(),
        createTextNode: text => ({ textContent: text }), body: new Element(),
        documentElement: new Element(), addEventListener() {} },
    window: { setInterval: (cb, delay) => intervals.push({ cb, delay }), setTimeout: () => 1, clearTimeout() {} },
    XMLHttpRequest: Request, Date: Clock, console
});
const poll = () => intervals.find(i => i.delay === 1000).cb();
assert.equal(element('vol').className, '');
state.playing.volume = { vol: 15, mute: 0, vtick: 1 };
poll();
assert.equal(element('vol').className, 'show');
assert.equal(element('volValue').textContent, '15');
assert.equal(element('volBars').children.filter(bar => bar.className === 'on').length, 15);
assert.equal(element('osdTime').textContent, 'LIVE');
assert.equal(element('osdState').textContent, '');
now += 3100; poll();
assert.equal(element('vol').className, '');
assert.equal(element('osd').className, 'show'); // Initial programme information is still timed.
now += 3100; poll();
assert.equal(element('osd').className, ''); // Volume feedback does not pin the playback bar open.
state.playing.volume = { vol: 15, mute: 1, vtick: 2 };
state.overlay = true; state.revision++;
poll();
assert.equal(element('volLabel').textContent, 'Muted');
assert.equal(element('vol').className, 'show muted');
state.playing.volume = { vol: 16, mute: 0, vtick: 3 };
poll(); // Same revision while the menu overlays live TV.
assert.equal(element('volValue').textContent, '16');
assert.equal(element('vol').className, 'show');
state.overlay = false; state.playing.mode = 'buffer'; delete state.playing.volume;
state.playing.player = { pos: 30000, state: 2, rate: 0, scrub: -1, vol: 14, mute: 0, vtick: 1 };
poll();
assert.equal(element('volValue').textContent, '14'); // Counter restart when ownership changes.
assert.match(element('osdState').textContent, /Paused/);
assert.match(element('osdTime').textContent, /behind live/);
state.playing.player.vol = -1;
poll();
assert.equal(element('vol').className, ''); // Passthrough suppresses an existing DVR volume indicator.
console.log('Live, overlay and buffered volume feedback, fade and playback isolation passed.');

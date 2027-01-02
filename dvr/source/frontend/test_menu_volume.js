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
element('brand').appendChild(new Element());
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
assert.equal(element('osdState').textContent, 'LIVE');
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

// A three-day capture retains only the final four hours. Scrubbing uses that
// window's coordinates rather than the capture's absolute clock.
state.playing.buffer = 72 * 3600;
state.playing.buffer_from = 68 * 3600;
state.playing.player = { pos: 71 * 3600000, state: 2, rate: 0,
    scrub: 70 * 3600000, vol: -1, mute: 0, vtick: 0 };
poll();
assert.equal(element('osdEnd').textContent, '4:00:00 buffered');
assert.equal(element('osdScrub').textContent, '◀ 2:00:00');
assert.equal(element('osdTarget').style.left, '576px');
state.playing.player.scrub = 3600000; // Target already reclaimed while paused.
poll();
assert.equal(element('osdTarget').style.left, '0px');
assert.match(element('osdScrub').textContent, /0:00$/);
console.log('Multi-day timeshift scrub labels and retained-window bounds passed.');

state.playing.live = true;
state.playing.now = { title: 'Programme title', description: 'The actual programme synopsis.' };
state.playing.info_mode = 1;
state.playing.subtitles = true;
state.playing.subtitle_text = 'Mixed case captions.\nA natural line break.';
poll();
assert.equal(element('osdTitle').textContent, 'Programme title');
assert.equal(element('infoPanel').textContent, 'The actual programme synopsis.');
assert.equal(element('infoPanel').style.display, 'block');
assert.deepEqual(element('subtitleText').children.filter(c => c.className === 'captionLine')
    .map(c => c.textContent), ['Mixed case captions.', 'A natural line break.']);
state.playing.now.description = 'Programme title';
poll();
assert.equal(element('infoPanel').style.display, 'none');
state.playing.now.description = '';
poll();
assert.equal(element('infoPanel').textContent, '');
assert.equal(element('infoPanel').style.display, 'none');
assert.equal(element('osdTitle').textContent, 'Programme title');
state.playing.info_mode = 2;
state.playing.diagnostics = { frequency: 'Test frequency' };
poll();
assert.equal(element('infoPanel').style.display, 'block');
assert.match(element('infoPanel').textContent, /Channel diagnostics\nFrequency: Test frequency/);
state.playing.subtitle_text = '<em>Literal caption text</em>';
poll();
assert.equal(element('subtitleText').children[0].textContent, '<em>Literal caption text</em>');
state.playing.subtitles = false;
poll();
assert.equal(element('subtitleText').children.length, 0);
// AirPlay pairing code: shown over live TV with no menu, over a menu, and gone once cleared.
state.overlay = false; delete state.airplay_pin;
poll();
assert.equal(element('airplayPin').className, '', 'pin step 1');
state.airplay_pin = '4821'; poll();
assert.equal(element('airplayPin').className, 'show', 'pin step 2');
assert.equal(element('airplayPinCode').textContent, '4821');
state.overlay = true; state.revision++; poll();
assert.equal(element('airplayPin').className, 'show', 'pin step 3');
state.playback = false; state.revision++; poll();
assert.equal(element('airplayPin').className, 'show', 'pin step 4');
delete state.airplay_pin; intervals.find(i => i.delay === 3000).cb();   // menu without playback: 3 s poll
assert.equal(element('airplayPin').className, '', 'pin step 5');
console.log('Caption casing/line breaks and description-only Info panel passed.');

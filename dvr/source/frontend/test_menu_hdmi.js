// Exercise HDMI Audio selection and its sidebar in the shipped menu.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
class Element {
    constructor() { this.children = []; this.style = {}; this.className = ''; this.textContent = ''; }
    get firstChild() { return this.children[0]; }
    appendChild(child) { this.children.push(child); }
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
    addEventListener() {}
}
const elements = new Map();
const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
let keydown, saved = 0;
const state = { revision: 1, page: 'hdmi-audio', title: 'HDMI AUDIO', rows: ['PCM [selected]', 'Dolby Passthrough'],
    selected: 0, status: 'Volume controlled by DVR in this mode', playback: false, clock: '12:00' };
class Request {
    open(method, url) { this.url = url; }
    setRequestHeader() {}
    send(body) {
        if (this.url === '/api/command') {
            const command = JSON.parse(body).command;
            if (command === 'DOWN') state.selected = 1;
            if (command === 'UP') state.selected = 0;
            if (command === 'OK') saved = state.selected;
            state.rows = ['PCM', 'Dolby Passthrough'].map((label, index) => label + (index === saved ? ' [selected]' : ''));
            state.status = state.selected ? 'Volume controlled by TV in this mode' : 'Volume controlled by DVR in this mode';
            state.revision++;
        }
        this.status = 200; this.readyState = 4; this.responseText = JSON.stringify(state); this.onreadystatechange();
    }
}
element('brand').appendChild(new Element());
const source = [...fs.readFileSync(path.join(__dirname, 'menu.html'), 'utf8').matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match => match[1]).join('\n');
vm.runInNewContext(source, { document: { getElementById: element, createElement: () => new Element(),
    body: new Element(), documentElement: new Element(), addEventListener: (event, callback) => { if (event === 'keydown') keydown = callback; } },
    window: { setInterval() {}, setTimeout: () => 1, clearTimeout() {} }, XMLHttpRequest: Request, Date, console });
const press = code => keydown({ keyCode: code, repeat: false, preventDefault() {} });
press(40);
assert.equal(element('metaStatus').textContent, 'Volume controlled by TV in this mode');
press(13);
assert.equal(element('metaTitle').textContent, 'Dolby Passthrough [selected]');
press(38); press(13);
assert.equal(element('metaTitle').textContent, 'PCM [selected]');
assert.equal(element('metaStatus').textContent, 'Volume controlled by DVR in this mode');
console.log('HDMI Audio options, selection and exact TV-volume sidebar message passed.');

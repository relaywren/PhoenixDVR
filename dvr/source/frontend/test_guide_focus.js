// Exercise initial and cached guide focus using the shipped grid renderer.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
class Element {
    constructor() { this.children = []; this.style = {}; this.className = ''; this.textContent = ''; }
    get firstChild() { return this.children[0]; }
    appendChild(child) { this.children.push(child); child.parentNode = this; }
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
}
const elements = new Map();
const el = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
const document = { getElementById: el, createElement: () => new Element(),
    createTextNode: text => ({ textContent: text }), body: new Element() };
const window = { setInterval() {} };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'guide.js'), 'utf8'),
    { document, window, Date, Image: class {} });
const guide = window.Guide;
let response;
guide.init({ request(method, url, body, callback) { response = callback; } });
guide.show({ guide_entry: 1, guide_channel: 'c25' });
const now = Math.floor(Date.now() / 1000), start = Math.floor(now / 1800) * 1800;
const channels = Array.from({ length: 26 }, (_, i) => ({ uuid: 'c' + i, number: '' + i, name: 'Channel ' + i }));
response({ now, start, channels, events: {} });
assert.equal(el('gPicName').textContent, 'Channel 25');
assert.equal(el('gRows').children.length, 8);
guide.key('UP');
assert.equal(el('gPicName').textContent, 'Channel 24');
guide.show({ guide_entry: 1, guide_channel: 'c25' });
assert.equal(el('gPicName').textContent, 'Channel 24'); // polling preserves navigation
guide.hide(); guide.show({ guide_entry: 1, guide_channel: 'c25' });
assert.equal(el('gPicName').textContent, 'Channel 24'); // return from programme detail
guide.hide(); guide.show({ guide_entry: 2, guide_channel: 'c9' });
assert.equal(el('gPicName').textContent, 'Channel 9'); // new menu opening follows buffer
guide.hide(); guide.show({ guide_entry: 3, guide_channel: null });
assert.equal(el('gPicName').textContent, 'Channel 9');
console.log('Guide focus, asynchronous loading, cached reopen and navigation preservation passed.');

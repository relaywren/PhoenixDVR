/* Exercise the web page's real rendering and button handlers without a DVR. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '../boot/rootfs/usr/local/sbin/phoenix-web.py'), 'utf8');
const html = source.split("PAGE = r'''")[1].split("'''", 1)[0];
const script = html.split('<script>')[1].split('</script>')[0];
const elements = new Map(), listeners = {}, calls = [], images = [];
class Element {
  constructor() { this.innerHTML = ''; this.value = ''; this.style = {}; this.classList = { add() {}, remove() {}, toggle() {}, contains() { return false; } }; }
  focus() {}
  querySelectorAll(selector) {
    const match = /^\[data-([\w-]+)\]$/.exec(selector);
    if (!match) return [];
    const field = match[1], out = [];
    const regex = new RegExp('<button\\b[^>]*data-' + field + '="([^"]+)"[^>]*>', 'g');
    for (const m of this.innerHTML.matchAll(regex)) {
      const key = field.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      out.push({ dataset: { [key]: m[1] }, addEventListener(name, fn) { this['on' + name] = fn; } });
    }
    return out;
  }
  querySelector() { return {}; }
}
const get = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
const context = vm.createContext({
  document: { getElementById: get, body: new Element(), querySelectorAll: () => [], hidden: false,
    addEventListener: (name, fn) => { listeners[name] = fn; } },
  navigator: {}, location: { hash: '' }, console, Date, Promise,
  setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
  XMLHttpRequest: class { open() {} send() {} },
  Image: class { constructor() { images.push(this); } },
  fixture: {}, calls,
});
vm.runInContext(script, context);
vm.runInContext("api = async (url, body) => { calls.push({url,body}); return fixture[url] || {}; };", context);

(async () => {
  vm.runInContext("page='remote'; remotePage();", context);
  const remote = get('main').innerHTML;
  assert(html.includes('id="remotePower" class="hide" aria-label="Power"'));
  get('remotePower').onclick();
  assert.strictEqual(calls.filter(c => c.url === '/api/key' && c.body.key === 'POWER').length, 1);
  assert.strictEqual((remote.match(/data-key="POWER"/g) || []).length, 0);
  assert(remote.indexOf('remote-top') < remote.indexOf('class="pad"'));
  assert(remote.indexOf('data-key="STOP"') < remote.indexOf('delete-keys'));
  assert(remote.indexOf('delete-keys') < remote.indexOf('keys digits'));
  assert(html.includes('touch-action: manipulation'));
  let prevented = false;
  listeners.dblclick({ target: { closest: () => true }, preventDefault() { prevented = true; } });
  assert(prevented);
  vm.runInContext("key('CH_UP'); key('CH_UP'); key('CH_UP');", context);
  assert.strictEqual(calls.filter(c => c.url === '/api/key' && c.body.key === 'CH_UP').length, 3);

  const now = Math.floor(Date.now()/1800000)*1800, channel = 'a'.repeat(32);
  context.fixture = {
    '/api/channels': { channels: [{uuid:channel,number:9,name:'Nine'}] },
    ['/api/guide/grid?start='+now]: {start:now,span:7200,now,channels:[
      {uuid:channel,number:9,name:'Nine',events:[{id:1,channel,title:'News <test>',start:now-600,stop:now+1200}]},
      {uuid:'b'.repeat(32),number:2,name:'Two & more',events:[]}]},
  };
  await vm.runInContext("page='guide'; guidePage();", context);
  const grid = get('main').innerHTML;
  assert(grid.includes('epg-scroll'));
  assert(grid.includes('Nine') && grid.includes('Two &amp; more'));
  assert(grid.includes('News &lt;test&gt;'));
  assert(grid.includes('data-cell="0:0"'));
  assert(grid.includes('epg-now') && grid.includes('class="dot"') === false);
  assert(!grid.includes('gridDetails'));
  const liveNow = Math.floor(Date.now()/1000);
  vm.runInContext("showEvent(" + JSON.stringify({id:1,channel,channel_name:'Nine',title:'News <test>',start:liveNow-600,stop:liveNow+1200,desc:'d'}) + ", {number:9,icon:''})", context);
  const sheet = get('sheetBody').innerHTML;
  assert(sheet.includes('ON NOW') && sheet.includes('data-watch="' + channel + '"'));
  assert(sheet.includes('Watch in VLC') && sheet.includes('/media/watch.m3u?channel=' + channel));
  assert(sheet.includes('data-rec="' + channel + ':1"') && sheet.includes('data-series='));
  vm.runInContext("closeSheet()", context);
  assert.strictEqual(get('sheetBody').innerHTML, '');

  const pictureEvent = {id:2,channel,channel_name:'Nine',title:'Show',start:now,stop:now+1200,image:'/api/img/96'};
  const showPicture = () => vm.runInContext('showEvent(' + JSON.stringify(pictureEvent) + ', {number:9,icon:"/api/icon/9"})', context);
  showPicture();
  assert(get('sheetBody').innerHTML.includes('src="/api/icon/9"'));
  const box = get('sheetPic'), firstImage = images.at(-1);
  assert.strictEqual(firstImage.src, '/api/img/96');
  assert.strictEqual(box.style.backgroundImage, undefined); // A missing picture leaves the logo visible.
  firstImage.onload();
  assert.strictEqual(box.style.backgroundImage, 'url("/api/img/96")');
  assert.strictEqual(box.innerHTML, '');
  showPicture();
  const staleImage = images.at(-1);
  elements.delete('sheetPic'); // A later programme owns a different sheet element.
  pictureEvent.image = '/api/img/97';
  showPicture();
  staleImage.onload();
  assert.strictEqual(get('sheetPic').style.backgroundImage, undefined);
  images.at(-1).onload();
  assert.strictEqual(get('sheetPic').style.backgroundImage, 'url("/api/img/97")');
  vm.runInContext('closeSheet()', context);
  assert(grid.includes('id="gridDay"'));
  assert.strictEqual(get('epgPrev').disabled, true);
  assert.strictEqual(get('epgNext').disabled, false);
  get('channelList').onclick();
  await Promise.resolve();
  assert(get('main').innerHTML.includes('id="allChannels"'));

  context.fixture['/api/now'] = {now,channels:[{uuid:channel,number:9,name:'Nine',icon:'',now:null,next:null}]};
  await vm.runInContext("page='now'; nowPage();", context);
  assert(!get('main').innerHTML.includes('Open stream'));
  assert(!get('main').innerHTML.includes('/media/channels/'));
  assert(get('main').innerHTML.includes('Watch in VLC'));
  const apps = vm.runInContext('appsSection()', context);
  assert(apps.includes('TVHClient') && apps.includes('TVHPlayer') && apps.includes('VLC'));
  assert(apps.includes('/media/playlist.m3u'));
  vm.runInContext("mediaKey='k1'", context);
  assert(vm.runInContext("vlcHref('recording', '" + 'c'.repeat(32) + "', 'Show')", context).startsWith('/media/watch.m3u?recording='));
  console.log('Web remote layout, guide image fallback, Watch in VLC, repeat presses, all-channel guide and stream-link regressions passed');
})().catch(e => { console.error(e); process.exitCode = 1; });

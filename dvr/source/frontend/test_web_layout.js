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
  setAttribute(name, value) { (this.attributes ||= {})[name] = value; }
  reportValidity() { return this.valid !== false; }
  querySelectorAll(selector) {
    this.selections ||= new Map();
    const cacheKey = selector + this.innerHTML;
    if (this.selections.has(cacheKey)) return this.selections.get(cacheKey);
    const match = /^\[data-([\w-]+)\]$/.exec(selector);
    if (!match) return [];
    const field = match[1], out = [];
    const regex = new RegExp('<(?:button|div|span|input|select|form|details)\\b[^>]*data-' + field + '="([^"]+)"[^>]*>', 'g');
    for (const m of this.innerHTML.matchAll(regex)) {
      const key = field.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      out.push({ dataset: { [key]: m[1] }, classList: { toggle(name, on) { this[name] = on; } },
        addEventListener(name, fn) { this['on' + name] = fn; } });
    }
    this.selections.set(cacheKey, out);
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
  await get('remotePower').onclick();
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
  await vm.runInContext('remoteSend', context);
  assert.strictEqual(calls.filter(c => c.url === '/api/key' && c.body.key === 'CH_UP').length, 3);
  const controls = ['PLAY_PAUSE','REWIND','FAST_FORWARD','SKIP_BACK','SKIP_FORWARD','LIVE','VOL_DOWN','MUTE','VOL_UP'];
  const buttons = get('main').querySelectorAll('[data-key]');
  for (const name of controls) {
    const button = buttons.find(b => b.dataset.key === name);
    assert(button, name + ' has a live remote button');
    await button.onclick();
    assert.strictEqual(calls.at(-1).url, '/api/key');
    assert.strictEqual(calls.at(-1).body.key, name);
  }
  let release;
  context.hold = () => new Promise(resolve => { release = resolve; });
  vm.runInContext("api = async (url, body) => { calls.push({url,body}); if(body.key === 'REWIND') await hold(); return {}; }; key('REWIND'); key('PLAY_PAUSE');", context);
  await Promise.resolve(); await Promise.resolve();
  assert.strictEqual(calls.at(-1).body.key, 'REWIND', 'next press waits for previous HTTP response');
  release(); await vm.runInContext('remoteSend', context);
  assert.strictEqual(calls.at(-1).body.key, 'PLAY_PAUSE');
  vm.runInContext("api = async (url, body) => { calls.push({url,body}); return fixture[url] || {}; };", context);

  // Theme changes update only styles/assets, preserving the active page and input.
  const remoteBeforeTheme = get('main').innerHTML;
  get('code').value = '1234';
  context.appearance = {key:'sapphire.0',id:'sapphire',css:':root { --phoenix-panel: #101828; }',logo:'/theme/logo.png?k=sapphire.0',color:'#080d16'};
  vm.runInContext('applyWebTheme(appearance)', context);
  assert.strictEqual(get('webTheme').textContent, context.appearance.css);
  assert.strictEqual(get('themeColor').content, '#080d16');
  assert.strictEqual(get('webLogo').src, '/theme/logo.png?k=sapphire.0');
  assert.strictEqual(get('main').innerHTML, remoteBeforeTheme);
  assert.strictEqual(get('code').value, '1234');
  const selected = [{id:'molten',name:'Molten',current:false},{id:'sapphire',name:'Sapphire',current:true}];
  context.themeListing = {themes:selected};
  vm.runInContext('main.innerHTML=themesSection(themeListing); applyWebTheme(appearance)', context);
  assert(get('main').querySelectorAll('[data-theme-card]').find(x=>x.dataset.themeCard==='sapphire').classList.current);
  assert(get('main').querySelectorAll('[data-theme]').find(x=>x.dataset.theme==='sapphire').classList.hide);
  assert(get('main').querySelectorAll('[data-theme-current]').find(x=>x.dataset.themeCurrent==='molten').classList.hide);
  const pendingThemes = [];
  context.themeHttp = () => new Promise(resolve => pendingThemes.push(resolve));
  vm.runInContext('http=themeHttp', context);
  const oldTheme = vm.runInContext('refreshWebTheme(true)', context);
  const newTheme = vm.runInContext('refreshWebTheme(true)', context);
  pendingThemes[1]({status:200,data:{...context.appearance,key:'molten.0',id:'molten',css:'molten',logo:'/phoenix.png',color:'#120b08'}});
  await newTheme;
  pendingThemes[0]({status:200,data:context.appearance}); await oldTheme;
  assert.strictEqual(get('webTheme').textContent,'molten','late polls cannot restore an older theme');
  assert.strictEqual(get('webLogo').src,'/phoenix.png');
  vm.runInContext('http=async()=>({status:503,data:{}})',context);
  await vm.runInContext('refreshWebTheme(true)', context);
  assert.strictEqual(get('webTheme').textContent,'molten','disconnects preserve the current appearance');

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

  // Recording playback uses the same transport; Go live stays specific to live TV.
  context.fixture['/api/status'] = {tv:{standby:false,playing:{title:'Recorded show',live:false,state:'Paused',volume:7,muted:true}}};
  vm.runInContext("page='remote'; remotePage();",context);
  await vm.runInContext('refreshTv()',context);
  assert.strictEqual(get('remoteState').textContent,'Paused · Muted');
  assert.strictEqual(get('main').querySelectorAll('[data-key]').find(b=>b.dataset.key==='LIVE').disabled,true);
  assert(get('main').innerHTML.includes('live TV and recordings'));
  assert(!get('main').innerHTML.includes("For recordings, use the box"));
  context.fixture['/api/status'].tv.playing={title:'Live channel',live:true,state:'Live TV',volume:10,muted:false};
  await vm.runInContext('refreshTv()',context);
  assert.strictEqual(get('main').querySelectorAll('[data-key]').find(b=>b.dataset.key==='LIVE').disabled,false);
  assert.strictEqual(get('remoteState').textContent,'Live TV · Volume 10/20');

  // Settings are native disclosure sections; direct saves do not navigate the TV.
  context.fixture['/api/status'] = {tv:{standby:false},name:'DVR',version:'test',uptime:60,addresses:[],tuners:[],disk:null};
  context.fixture['/api/devices'] = {devices:[]};
  context.fixture['/api/themes'] = {themes:[]};
  await vm.runInContext("page='settings'; settingsOpen.add('themes'); settingsPage();", context);
  const settings = get('main').innerHTML;
  for (const id of ['box','themes','channels','epg','live','recording','audio','airplay','network','updates','devices']) {
    assert(settings.includes('data-section="' + id + '"'), id + ' has an expanding section');
  }
  assert(settings.includes('data-section="themes" open'));
  assert(!settings.includes('Configure Volume Buttons'));
  context.updateSettings = {installed:'2027.01.01-build74',target:'2026.12.31-build71',phase:'confirmed',
    message:'Phoenix 2026.12.31-build71 is installed and running.',busy:false,rollback:true};
  vm.runInContext("renderSettingsSection('updates',updateSettings,document.getElementById('settings-updates'))",context);
  assert(get('settings-updates').innerHTML.includes('2027.01.01-build74'));
  assert(!get('settings-updates').innerHTML.includes('build71'), 'old confirmed transaction is not the current build');
  context.updateSettings = {...context.updateSettings,phase:'ready',target:'2027.01.02-build75',
    message:'Signature verified. Ready to install Phoenix 2027.01.02-build75.'};
  vm.runInContext("renderSettingsSection('updates',updateSettings,document.getElementById('settings-updates'))",context);
  assert(get('settings-updates').innerHTML.includes('2027.01.01-build74'));
  assert(get('settings-updates').innerHTML.includes('2027.01.02-build75'), 'pending target remains distinct from installed build');
  context.liveSettings = {maximum_gb:8,timeshift_gb:null,timeshift_continuous:false,menu_overlay:false,resume:true,hdmi_audio:'pcm'};
  vm.runInContext("renderSettingsSection('live',liveSettings,document.getElementById('settings-live'))",context);
  get('bufferGb').value='2';get('resumeChannel').checked=false;get('menuOverlay').checked=true;get('continuousBuffer').checked=true;
  context.fixture['/api/settings/live'] = {ok:true};
  const submitter={disabled:false};
  get('liveForm').onsubmit({preventDefault(){},submitter});
  await Promise.resolve();await Promise.resolve();await Promise.resolve();
  const saved = calls.findLast(c=>c.url==='/api/settings/live' && c.body);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(saved.body)),{timeshift_gb:2,menu_overlay:true,resume:false,timeshift_continuous:true});
  assert(!calls.slice(calls.indexOf(saved)).some(c=>c.url==='/api/key'),'saving settings does not drive the remote');
  context.airplaySettings = {enabled:false,pin:false,picture:'balanced',audio_delay_ms:0,delay_max:500,delay_step:20,name:'phoenix',
    state:'off',device:'',pictures:[{id:'low',name:'Low delay'},{id:'balanced',name:'Balanced'},{id:'smooth',name:'Smooth'}]};
  vm.runInContext("renderSettingsSection('airplay',airplaySettings,document.getElementById('settings-airplay'))",context);
  assert(get('settings-airplay').innerHTML.includes('phoenix'), 'AirPlay shows the setup name');
  get('airplayOn').checked=true;get('airplayPin').checked=false;get('airplayPicture').value='low';get('airplayDelay').value='-40';
  context.fixture['/api/settings/airplay'] = {ok:true};
  get('airplayForm').onsubmit({preventDefault(){},submitter:{disabled:false}});
  await Promise.resolve();await Promise.resolve();await Promise.resolve();
  const airplaySaved = calls.findLast(c=>c.url==='/api/settings/airplay' && c.body);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(airplaySaved.body)),{airplay_enabled:true,airplay_pin:false,airplay_picture:'low',airplay_audio_delay_ms:-40});
  vm.runInContext("renderSettingsSection('airplay',Object.assign({},airplaySettings,{enabled:true,state:'failed',error:'missing command chroot'}),document.getElementById('settings-airplay'))",context);
  assert(get('settings-airplay').innerHTML.includes('Could not start (missing command chroot); retrying'), 'AirPlay names what stopped it starting');
  vm.runInContext("renderSettingsSection('airplay',Object.assign({},airplaySettings,{enabled:true,state:'ready',code:'0427'}),document.getElementById('settings-airplay'))",context);
  assert(get('settings-airplay').innerHTML.includes('Code for the phone: <b class="airplay-code">0427</b>'), 'AirPlay shows the pairing code');
  vm.runInContext("renderSettingsSection('airplay',Object.assign({},airplaySettings,{paired:[{name:'Test iPhone',model:'iPhone15,2'},{name:'',model:''}]}),document.getElementById('settings-airplay'))",context);
  assert(get('settings-airplay').innerHTML.includes('Paired phones (typed a code): 2 &mdash; Test iPhone (iPhone15,2), Phone paired before names were kept'), 'AirPlay lists paired phones');
  assert(get('settings-airplay').innerHTML.includes('id="airplayForget"'), 'AirPlay offers to forget paired phones');
  vm.runInContext("renderSettingsSection('airplay',airplaySettings,document.getElementById('settings-airplay'))",context);
  assert(!get('settings-airplay').innerHTML.includes('id="airplayForget"'), 'nothing to forget: no button');
  context.channelSettings={channels:[{uuid:channel,name:'Nine',number:9,enabled:true}],scan:null};
  vm.runInContext("renderSettingsSection('channels',channelSettings,document.getElementById('settings-channels'))",context);
  const checkbox=get('settings-channels').querySelectorAll('[data-channel]')[0];
  checkbox.checked=false;context.fixture['/api/settings/channels']={ok:false,message:'Backend refused'};
  await checkbox.onchange();
  assert.strictEqual(checkbox.checked,true,'failed change restores the checkbox');
  assert.strictEqual(checkbox.disabled,false);

  // Custom XMLTV URLs use the loader; unchanged URLs retain mappings on ordinary saves.
  context.epgSettings={config:{url:'https://preset.example/guide.xml',mode:'off',hours:12,mapping:{}},status:{},
    feeds:[{id:'preset',name:'Preset',url:'https://preset.example/guide.xml'}],
    modes:[{id:'off',name:'Aerial only'},{id:'supplement',name:'XMLTV + fallback'}],catalogue:{},channels:[],feed_load:{state:'idle',message:''}};
  vm.runInContext("renderSettingsSection('epg',epgSettings,document.getElementById('settings-epg'))",context);
  assert(get('settings-epg').innerHTML.includes('id="epgCustom"'));
  get('epgCustom').onclick();
  assert.strictEqual(get('epgUrl').required,true);
  assert.strictEqual(get('epgUrl').disabled,false);
  assert.strictEqual(get('epgCustomFields').hidden,false);
  get('epgUrl').value='https://guide.example/custom.xml.gz?key=example';
  get('epgMode').value='1';get('epgHours').value='1';
  context.fixture['/api/settings/epg']=Object.assign({ok:true},context.epgSettings);
  await get('epgLoad').onclick({target:submitter});
  const loaded=calls.findLast(c=>c.url==='/api/settings/epg' && c.body);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(loaded.body)),{action:'load',url:'https://guide.example/custom.xml.gz?key=example',mode:'supplement',hours:12});
  context.epgSettings.config.url='https://guide.example/custom.xml.gz?key=example';
  vm.runInContext("renderSettingsSection('epg',epgSettings,document.getElementById('settings-epg'))",context);
  get('epgFeed').value='2';get('epgUrl').value=context.epgSettings.config.url;
  get('epgMode').value='1';get('epgHours').value='0';
  get('epgForm').onsubmit({preventDefault(){},submitter});
  await Promise.resolve();await Promise.resolve();
  const edited=calls.findLast(c=>c.url==='/api/settings/epg' && c.body);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(edited.body)),{mode:'supplement',hours:6});
  get('epgFeed').value='1';get('epgFeed').onchange();
  assert.strictEqual(get('epgCustomFields').hidden,true);
  assert.strictEqual(get('epgUrl').disabled,true,'hidden URL does not block preset form validation');
  context.epgSettings.config.mapping={[channel]:'missing-source'};
  context.epgSettings.channels=[{uuid:channel,name:'Nine'}];
  vm.runInContext("renderSettingsSection('epg',epgSettings,document.getElementById('settings-epg'))",context);
  assert(get('settings-epg').innerHTML.includes('Unavailable in this feed: missing-source'));
  assert(/selected disabled>Unavailable in this feed/.test(get('settings-epg').innerHTML),'missing saved mappings are not shown as Automatic');
  console.log('Web remote layout, guide image fallback, Watch in VLC, repeat presses, all-channel guide and stream-link regressions passed');
})().catch(e => { console.error(e); process.exitCode = 1; });

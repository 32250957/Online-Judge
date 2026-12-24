// Exercise the shipped client at real schedule boundaries without a browser clock dependency.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const script = fs.readFileSync(path.join(__dirname, '../app/static/site-appearance.js'), 'utf8');
const epoch = Date.parse('2026-11-11T00:00:00Z');

function page(overrides = {}) {
    const config = {configured_theme:'pepero', color_mode:'light', motion_enabled:true,
        server_now:new Date(epoch).toISOString(), starts_at:null, ends_at:null, ...overrides};
    const classes = new Set();
    const timers = new Map();
    const listeners = new Map();
    let tick = 0, sequence = 0, intervalCount = 0, fetchCount = 0;
    let nextReply = null;
    const codeInput = {value:'print("keep my unsent code")'};
    const document = {hidden:false, body:{classList:{
        toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
        contains(name) { return classes.has(name); },
    }, style:{setProperty(){}}}, getElementById(id) {
        return id === 'site-appearance-config' ? {textContent:JSON.stringify(config)} : codeInput;
    }, addEventListener(name, action){listeners.set(name, action);}};
    const window = {addEventListener(name, action){listeners.set(name, action);}, dispatchEvent(){}};
    vm.runInNewContext(script, {document, window, Date, JSON, Number, Event,
        performance:{now:()=>tick}, matchMedia:()=>({matches:false}),
        setTimeout(action, delay){const id=++sequence; timers.set(id, {at:tick+delay, action}); return id;},
        clearTimeout(id){timers.delete(id);}, setInterval(){intervalCount++;},
        fetch:async()=>{fetchCount++; if (!nextReply) throw Error('offline'); return {ok:true,json:async()=>nextReply};},
        requestAnimationFrame(){},
    });
    return {classes, codeInput, timers, listeners,
        get intervalCount(){return intervalCount;}, get fetchCount(){return fetchCount;},
        reply(value){nextReply=value;},
        async refresh(){await listeners.get('pageshow')?.();},
        advance(ms){
            const target = tick + ms;
            while (true) {
                const next = [...timers].sort((a,b)=>a[1].at-b[1].at).find(([,v])=>v.at<=target);
                if (!next) break;
                tick=next[1].at; timers.delete(next[0]); next[1].action();
            }
            tick=target;
        },
    };
}

test('future event starts and ends in an open problem page, retaining code', () => {
    const app=page({starts_at:new Date(epoch+1000).toISOString(), ends_at:new Date(epoch+2000).toISOString()});
    const code=app.codeInput.value;
    assert.equal(app.classes.has('event-theme'), false);
    app.advance(1010);
    assert.equal(app.classes.has('event-light'), true);
    assert.equal(app.codeInput.value, code);
    app.advance(1000);
    assert.equal(app.classes.has('event-theme'), false);
    assert.equal(app.codeInput.value, code);
    assert.equal(app.fetchCount, 0); // Known deadlines work even while offline.
});

test('immediate unlimited dark theme never schedules an end', () => {
    const app=page({color_mode:'dark', motion_enabled:false});
    assert.equal(app.classes.has('event-dark'), true);
    assert.equal(app.classes.has('event-still'), true);
    assert.equal(app.timers.size, 0);
    app.advance(10*365*86400000);
    assert.equal(app.classes.has('event-theme'), true);
});

test('new server settings replace an old timer without navigation', async () => {
    const app=page({ends_at:new Date(epoch+1000).toISOString()});
    app.reply({configured_theme:'pepero',color_mode:'dark',motion_enabled:true,server_now:new Date(epoch).toISOString(),starts_at:null,ends_at:null});
    await app.refresh();
    assert.equal(app.classes.has('event-dark'), true);
    assert.equal(app.timers.size, 0);
    app.advance(2000);
    assert.equal(app.classes.has('event-theme'), true);
    app.reply({configured_theme:'default',color_mode:'light',server_now:new Date(epoch+2000).toISOString()});
    await app.refresh();
    assert.equal(app.classes.has('event-theme'), false);
});

test('preview is isolated from global theme polling', async () => {
    const app=page({preview:true});
    assert.equal(app.intervalCount, 0);
    assert.equal(app.listeners.has('pageshow'), false);
    assert.equal(app.classes.has('event-theme'), true);
});

test('dates farther than the browser timer limit do not activate early', () => {
    const future = 40*86400000;
    const app=page({starts_at:new Date(epoch+future).toISOString()});
    app.advance(2147483647);
    assert.equal(app.classes.has('event-theme'), false);
    app.advance(future-2147483647+10);
    assert.equal(app.classes.has('event-theme'), true);
});

test('live worker counts distinguish active, offline, and polling failure', async () => {
    const source = fs.readFileSync(path.join(__dirname, '../app/static/interactive-theme.js'), 'utf8');
    const counts = [{}, {}], label = {};
    let offline, refresh, count = 2;
    const document = {
        documentElement: {},
        getElementById: id => id === 'front-queue-card' ? {} : null,
        querySelector: name => ({
            '[data-worker-label]':label,
            '[data-worker-status]':{classList:{toggle(_, state){ offline = state; }}},
        })[name],
        querySelectorAll: name => name === '[data-worker-count]' ? counts : [],
    };
    const window = {addEventListener(){}, matchMedia:()=>({matches:true}), setInterval(fn){refresh=fn;}};
    vm.runInNewContext(source, {window, document, requestAnimationFrame(){}, AbortSignal:{timeout(){}},
        fetch:async()=>({ok:count !== null,json:async()=>({queue:{active_workers:count}})})});
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(counts.map(x=>x.textContent), ['2개', '2개']);
    assert.equal(offline,false);
    count = 0;
    await refresh();
    assert.equal(label.textContent, '채점 워커 응답 없음');
    assert.equal(offline,true);
    count = null;
    await refresh();
    assert.equal(label.textContent, '워커 상태 확인 불가');
    assert.equal(counts[0].textContent, '—');
    count = 1;
    await refresh();
    assert.equal(label.textContent, '채점 워커 1개 활성');
    assert.equal(offline,false);
});

test('editor completion follows the active language and receiver', () => {
    const {choices}=require('../app/static/completion.js');
    for (const [lang,before,expected] of [
        ['python','pri','print'],['c','prin','printf'],['cpp','std::vec','vector'],
        ['java','System.out.pri','println'],['python','sys.stdin.re','readline'],
        ['cpp','#inc','include'],['python','tot','total_cost']
    ]) assert.ok(choices(lang,before,'total_cost = 0',false).includes(expected));
    assert.deepEqual(choices('python','prin','',false),['print']);
    assert.deepEqual(choices('java','p','',false),[]);
    assert.ok(choices('java','p','',true).includes('public'));
    assert.deepEqual(choices('java','System.out.','',false),['print','println','printf','flush']);
});

test('line comparison preserves input and handles large changes',()=>{
    const {lineChanges}=require('../app/static/workspace.js');
    for (const [old,current] of [['a\nb\nc','a\nnew\nb\nc'],['<b>',''],['','\n'],
        ['a\n'.repeat(1500),'b\n'.repeat(2000)]]) {
        const rows=lineChanges(old,current);
        assert.equal(rows.filter(([mark])=>mark!=='+').map(row=>row[1]).join('\n'),old);
        assert.equal(rows.filter(([mark])=>mark!=='-').map(row=>row[1]).join('\n'),current);
    }
});

test('simple typed receivers narrow local method suggestions',()=>{
    const {choices}=require('../app/static/completion.js');
    for (const [lang,src,include,exclude] of [
        ['python','a = []','append','keys'],['python','a = {}','items','append'],
        ['java','Scanner a = new Scanner(System.in);','nextInt','substring'],
        ['cpp','std::stack<int> a;','top','push_back']
    ]) {
        const words=choices(lang,'a.',src,false);
        assert.ok(words.includes(include));
        assert.ok(!words.includes(exclude));
    }
});

test('Christmas ends on schedule and switches to Pepero without a reload', async () => {
    const app = page({configured_theme:'christmas', ends_at:new Date(epoch+1000).toISOString()});
    assert.ok(app.classes.has('event-christmas') && !app.classes.has('event-pepero'));
    app.advance(1010);
    assert.ok(!app.classes.has('event-theme') && !app.classes.has('event-christmas'));
    app.reply({configured_theme:'pepero', server_now:new Date(epoch+1100).toISOString(), color_mode:'dark'});
    await app.refresh();
    assert.ok(app.classes.has('event-pepero') && !app.classes.has('event-christmas'));
});

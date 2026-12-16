const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function harness(request, now = () => 0, ownPeer = false, diagnostic = () => {}) {
  const exports = {}; const configs = [];
  let pc;
  const timers = new Map(); const delays = []; let counter = 0;
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/spectator-session.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  vm.runInNewContext(code, { console: { info: diagnostic }, exports, RTCPeerConnection: function (config) { configs.push(config); return pc; }, AbortController, performance: { now }, crypto: { randomUUID: () => `attempt-${++counter}` },
    navigator:{mediaDevices:{getDisplayMedia:()=>assert.fail('User screen capture forbidden'),
      getUserMedia:()=>assert.fail('User camera/microphone capture forbidden')}},
    setTimeout: (fn, delay) => { delays.push(delay); const id=++counter; timers.set(id,fn); return id; }, clearTimeout: (id) => timers.delete(id) });
  const events=[], calls=[];
  pc={ iceGatheringState:'complete',connectionState:'new',closed:0,
    localDescription:{type:'offer',sdp:'synthetic'},directions:[],
    addTransceiver: (...args) => pc.directions.push(args),
    createOffer: async () => ({type:'offer',sdp:'synthetic'}),
    setLocalDescription: async () => {},setRemoteDescription: async () => {},
    getReceivers: () => [], close: () => pc.closed++,
  };
  const session=new exports.SpectatorSession('queue', { ...(ownPeer ? {} : { peer:()=>pc }),
    request: async (url,init) => { calls.push({url,init}); return request(url,init); },
    onStream:(s)=>events.push(['stream',s]),onStatus:(s)=>events.push(['status',s]),
  });
  return {session,pc,calls,events,timers,delays,configs};
}

test('slow authority response does not add another 700ms to the media lease gap', async () => {
  let now = 0;
  const h = harness(async (url) => {
    if (url.endsWith('spectator-token')) return {token: 'fake'};
    if (url.endsWith('spectator-offer')) return {answer: {type:'answer', sdp:'synthetic'}};
    if (url.endsWith('spectator-renew')) now += 1100;
    return {ok:true};
  }, () => now);
  await h.session.start();
  await Promise.resolve(); await Promise.resolve();
  assert.equal(h.delays.at(-1), 0);
  h.session.stop();
});

test('stop while token is pending cannot recreate a peer; cleanup is scoped to attempt',async()=>{
  let resolve;
  const h=harness((url)=>url.endsWith('spectator-token') ? new Promise(r=>resolve=r) : Promise.resolve({ok:true}));
  const starting=h.session.start();
  h.session.stop();
  resolve({token:'fake-spectator-secret'});
  await starting;
  assert.equal(h.pc.directions.length,0);
  const close=h.calls.find(c=>c.url.endsWith('spectator-close'));
  const token=h.calls.find(c=>c.url.endsWith('spectator-token'));
  assert.equal(close.init.json.attempt_id,token.init.json.attempt_id);
  assert.ok(!h.calls.some(c=>c.url.includes('?')));
});

test('viewer uses recvonly video; token goes only in header and cleanup closes peer',async()=>{
  const h=harness(async(url)=>url.endsWith('spectator-token') ? {token:'fake-spectator-secret'} :
    url.endsWith('spectator-offer') ? {answer:{type:'answer',sdp:'synthetic'}} : {ok:true});
  await h.session.start();
  assert.equal(h.pc.directions.length,1);
  assert.equal(h.pc.directions[0][0],'video');
  assert.equal(h.pc.directions[0][1].direction,'recvonly');
  const offer=h.calls.find(c=>c.url.endsWith('spectator-offer'));
  assert.equal(offer.init.headers['X-Spectator-Token'],'fake-spectator-secret');
  assert.ok(!JSON.stringify(offer.init.json).includes('secret'));
  h.session.stop();
  assert.equal(h.pc.closed,1);
  assert.equal(h.timers.size,0);
});

test('revocation during SDP prevents applying the delayed answer',async()=>{
  let resolve; let applied=0;
  let offered;
  const atOffer=new Promise(r=>offered=r);
  const h=harness((url)=>url.endsWith('spectator-token') ? Promise.resolve({token:'fake'}) :
    url.endsWith('spectator-offer') ? new Promise(r=>{resolve=r;offered();}) : Promise.resolve({ok:true}));
  h.pc.setRemoteDescription=async()=>{applied++;};
  const pending=h.session.start();
  await atOffer;
  h.session.stop(); resolve({answer:{type:'answer',sdp:'synthetic'}});
  await pending;
  assert.equal(applied,0);
  assert.equal(h.pc.closed,1);
});

test('renewal refusal stops local media and requires explicit retry',async()=>{
  const h=harness(async(url)=>{
    if(url.endsWith('spectator-token')) return {token:'fake'};
    if(url.endsWith('spectator-offer')) return {answer:{type:'answer',sdp:'synthetic'}};
    if(url.endsWith('spectator-renew')) throw new Error('revoked');
    return {ok:true};
  });
  await h.session.start();
  await Promise.resolve(); await Promise.resolve();
  assert.equal(h.pc.closed,1);
  assert.ok(h.events.some(e=>e[0]==='status' && e[1]==='error'));
  assert.equal(h.timers.size,0);
});

test('stalled renewal locally cuts video and selects fallback without waiting for network',async()=>{
  const h=harness(async(url)=>{
    if(url.endsWith('spectator-token')) return {token:'fake'};
    if(url.endsWith('spectator-offer')) return {answer:{type:'answer',sdp:'synthetic'}};
    if(url.endsWith('spectator-renew')) return new Promise(()=>{});
    return {ok:true};
  });
  await h.session.start();
  assert.equal(h.timers.size,1);
  h.timers.values().next().value();
  assert.equal(h.pc.closed,1);
  assert.ok(h.events.some(e=>e[0]==='status'&&e[1]==='error'));
  assert.equal(h.timers.size,0);
});

test('viewer peer uses the static ICE servers returned with the grant (card #357)', async () => {
  const servers = [{ urls: 'stun:stun.example.invalid:19302' }];
  const h = harness(async (url) => {
    if (url.endsWith('spectator-token')) return {token: 'fake', ice_servers: servers};
    if (url.endsWith('spectator-offer')) return {answer: {type:'answer', sdp:'synthetic'}};
    return {ok:true};
  }, () => 0, true);
  await h.session.start();
  assert.equal(JSON.stringify(h.configs), JSON.stringify([{ iceServers: servers }]));
  h.session.stop();
});

test('viewer peer falls back to no ICE servers only when the grant has none', async () => {
  const h = harness(async (url) => {
    if (url.endsWith('spectator-token')) return {token: 'fake'};
    if (url.endsWith('spectator-offer')) return {answer: {type:'answer', sdp:'synthetic'}};
    return {ok:true};
  }, () => 0, true);
  await h.session.start();
  assert.equal(JSON.stringify(h.configs), JSON.stringify([{ iceServers: [] }]));
  h.session.stop();
});


test('card 360 forwards ephemeral ticket only in the offer and reports relay without secrets', async () => {
  const logs = [];
  const servers = [{urls: 'turn:relay.invalid:3478', username: 'fake-user', credential: 'fake-password'}];
  const h = harness(async (url) => {
    if (url.endsWith('spectator-token')) return {token: 'fake-token', ice_servers: servers, turn_ticket: 'fake-ticket'};
    if (url.endsWith('spectator-offer')) return {answer: {type: 'answer', sdp: 'synthetic'}};
    return {ok: true};
  }, () => 0, true, (...args) => logs.push(args));
  await h.session.start();
  assert.equal(h.calls.find(c => c.url.endsWith('spectator-offer')).init.json.turn_ticket, 'fake-ticket');
  assert.equal(JSON.stringify(h.configs), JSON.stringify([{iceServers: servers}]));
  h.pc.getStats = async () => new Map([
    ['pair', {type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'local', remoteCandidateId: 'remote'}],
    ['local', {candidateType: 'relay', address: 'private-address', username: 'fake-user', credential: 'fake-password'}],
    ['remote', {candidateType: 'host'}],
  ]);
  h.pc.connectionState = 'connected';
  h.pc.onconnectionstatechange();
  await Promise.resolve(); await Promise.resolve();
  assert.ok(logs.some(args => args[0] === 'espectador_relay' && args[1].relay === true));
  for (const secret of ['fake-user', 'fake-password', 'fake-ticket', 'private-address']) assert.ok(!JSON.stringify(logs).includes(secret));
  h.session.stop();
});

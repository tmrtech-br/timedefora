const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function component(name, named=false) {
  const code=ts.transpileModule(fs.readFileSync(path.join(__dirname,`../src/components/${name}.tsx`),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020,jsx:ts.JsxEmit.ReactJSX},
  }).outputText;
  const exports={};
  vm.runInNewContext(code,{exports,require:(id)=>{
    if(id.endsWith('.module.css')) return {__esModule:true,default:{}};
    if(id==='@/lib/api') return {api:async()=>{},put:async()=>{},ApiError:Error};
    if(id==='@/lib/spectator-session') return {SpectatorSession:class{}};
    if(id==='@/components/ShareStream') return {__esModule:true,default:()=>null};
    if(id==='@/components/ui') return component('ui',true);
    if(id.startsWith('./')) return component(id.slice(2),true);
    if(id.startsWith('@/components/')) return {__esModule:true,default:component(id.slice('@/components/'.length))};
    return require(id);
  }});
  return named ? exports : exports.default;
}

const Viewer=component('SpectatorVideo');
function render(channel,state={}) {
  return renderToStaticMarkup(React.createElement(Viewer,{
    reservationId:'queue',title:'Synthetic game',sharePath:'/jogos/synthetic',publicStream:channel,
    onSaved:()=>{},onSavingChange:()=>{},canJoin:false,
    state:{state:'player_opted_out',configured:true,enabled:false,broadcast_allowed:true,reason:'privacy_not_proven',...state},
  }));
}
test('active player opt-out displays existing registered public stream without private peer',()=>{
  const html=render({provider:'twitch',channel_name:'synthetic-channel',external_url:null,status:'live'});
  assert.match(html,/jogador escolheu não transmitir/);
  assert.match(html,/player\.twitch\.tv/);
  assert.match(html,/synthetic-channel/);
  assert.ok(!html.includes('<video'));
});
test('missing public stream preserves waiting-room empty state',()=>{
  const html=render(null);
  assert.match(html,/Transmissão pública não configurada/);
  assert.ok(!html.includes('<iframe'));
  assert.ok(!html.includes('<video'));
});
test('PS4 never renders spectator controls or unavailable notice even with stale availability',()=>{
  for (const state of ['available','unavailable','player_opted_out']) {
    const html=render(null,{platform_code:'PS4',state,enabled:true});
    assert.ok(!html.includes('Modo Espectador'));
    assert.ok(!html.includes('spectator-title'));
    assert.ok(!html.includes('<video'));
    assert.ok(!html.includes('role="switch"'));
    assert.match(html,/Transmissão pública não configurada/);
  }
});
test('review gate and arrival of turn cannot render a private video element',()=>{
  assert.ok(!render(null,{state:'unavailable',enabled:false}).includes('<video'));
  assert.match(render(null,{state:'your_turn',enabled:false}),/Chegou sua vez/);
});

test('consent information remains in modal; waiting room and active player share preference',()=>{
  const html=render(null);
  assert.match(html,/Ler informações/);
  assert.match(html,/role="switch"/);
  assert.ok(!html.includes('Somente o vídeo'));
  const source=fs.readFileSync(path.join(__dirname,'../src/components/SpectatorPreference.tsx'),'utf8');
  const paragraphs=[...source.slice(source.indexOf('/** Same player')).matchAll(/<p>([\s\S]*?)<\/p>/g)].map(match=>match[1].replace(/\s+/g,' ').trim());
  const expected=require('../e2e/fixtures/mel0138-information.json');
  assert.deepEqual(paragraphs, [expected[0],expected[1],expected[3]]);
  for(const term of [/vídeo que o PS5 envia/,/Não capturamos nem transmitimos a tela/,
    /a qualquer momento, inclusive durante a partida/,/transmissão pública cadastrada/,
    /Registramos e mantemos identificadores/,/prazo de retenção/]) assert.match(paragraphs.join(' '),term);
  const Preference=component('SpectatorPreference');
  const optout=renderToStaticMarkup(React.createElement(Preference,{
    reservationId:'active-queue',allowed:false,onSaved:()=>{},
  }));
  assert.ok(!optout.includes('checked=""'));
  const player=fs.readFileSync(path.join(__dirname,'../src/app/jogar/[sessionId]/page.tsx'),'utf8');
  assert.match(player,/<SpectatorPreference/);
});

test('consent renders the exact server policy without a duplicate client text',()=>{
  const {SpectatorProtectionNotice}=component('SpectatorPreference',true);
  const guarded=renderToStaticMarkup(React.createElement(SpectatorProtectionNotice,{message:require('../e2e/fixtures/mel0138-information.json')[2]}));
  assert.match(guarded,/proteção de tela é exigida/);
  assert.match(guarded,/pode falhar ou demorar/);
  const message='A proteção de tela não é exigida: sem proteção, menus, avisos e dados pessoais podem aparecer.';
  const unguarded=renderToStaticMarkup(React.createElement(SpectatorProtectionNotice,{message}));
  assert.equal(unguarded,`<p>${message}</p>`);
  for(const term of [/não é exigida/,/sem proteção/,/menus/,/avisos/,/dados pessoais/]) assert.match(unguarded,term);
  assert.ok(!unguarded.includes('Sem proteção válida, a fila recebe'));
});

test('disabled protection uses registered fallback with no private video',()=>{
  const html=render({provider:'kick',channel_name:'synthetic-channel',external_url:null,status:'live'},
                    {state:'unavailable',enabled:false,reason:'screen_guard_disabled'});
  assert.match(html,/player\.kick\.com/);
  assert.ok(!html.includes('<video'));
});

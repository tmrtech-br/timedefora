const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
function load() {
 const context = { exports: {}, Error, Date };
 vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/lib/recognizeGames.ts', 'utf8'),
  {compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText, context);
 return context.exports.recognizeGames;
}
const games = [{game_id:'one',title:'Um'}, {game_id:'two',title:'Dois'}];
const result = (id, extra={}) => ({ok:true,state:'streaming',message:'OK',data:{game_id:id,recognition_token:id,title_id:'CUSA00001',title_name:'Nome exato',closed:true,...extra}});
test('dois jogos: salva cada sucesso antes do próximo; só repete os falhos', async () => {
 const recognize = load(); const events = [];
 const ports = {token:g=>g.game_id, start:async(g)=>{events.push('start:'+g.game_id); return result(g.game_id)},
  poll:async()=>assert.fail('não deveria consultar'), save:async(g)=>events.push('save:'+g.game_id), progress:()=>{}, wait:async()=>{}, stopped:()=>false};
 const statuses = await recognize(games,ports);
 assert.deepEqual(events,['start:one','save:one','start:two','save:two']);
 assert.equal(statuses.filter(s=>s.state==='saved').length,2);
});
test('ausente falha só ele, aviso interrompe fila, sucesso salvo permanece', async () => {
 const recognize = load(); const saved=[];
 const ports = {token:g=>g.game_id,start:async(g)=>g.game_id==='one'?{...result('one'),ok:false,data:{...result('one').data,safe_to_continue:true}}:result('two'),
  poll:async()=>{},save:async(g)=>saved.push(g.game_id),progress:()=>{},wait:async()=>{},stopped:()=>false};
 const statuses=await recognize(games,ports);
 assert.equal(statuses[0].state,'failed'); assert.deepEqual(saved,['two']);
 ports.start=async()=>({...result('one'),ok:false,data:{safe_to_continue:false}});
 saved.length=0;
 const stopped=await recognize(games,ports);
 assert.equal(stopped[1].state,'failed'); assert.deepEqual(saved,[]);
});
test('resultado de outra execução nunca é salvo',async()=>{
 const recognize=load();let saves=0;
 const statuses=await recognize(games,{token:()=> 'expected',start:async()=>result('one'),poll:async()=>{},save:async()=>saves++,progress:()=>{},wait:async()=>{},stopped:()=>false});
 assert.equal(saves,0);assert.equal(statuses[0].state,'failed');
});

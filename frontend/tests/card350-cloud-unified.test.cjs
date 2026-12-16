const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(relPath) {
  const src = fs.readFileSync(path.join(__dirname, '..', relPath), 'utf8');
  const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(js, { module: mod, exports: mod.exports, require });
  return mod.exports;
}
const cloud = loadTs('src/lib/ps5Cloud.ts');
const opt = (name, id, extra = {}) => ({ name, platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: id, ...extra });

test('card 350: console Remote Play escolhido com mesmo nome no Cloud confirma sozinho (sem 2º pedido)', () => {
  const r = cloud.resolveCloudAutoSelection({ remoteName: 'PS5 Sala', explicitRemoteChoice: true, options: [opt('ps5 sala', 'c1'), opt('PS5 Quarto', 'c2')] });
  assert.deepEqual({ ...r }, { optionId: 'c1', confirmed: true, auto: true });
  // O payload enviado ao salvar leva a confirmação, sem DUID.
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: r.optionId, confirmed: r.confirmed }) }, { ps5_cloud_option_id: 'c1', ps5_cloud_confirmed: true });
});

test('card 362: sem escolha explícita ou sem nome idêntico nunca confirma sozinho (usa "Usar outro console Cloud")', () => {
  const inferred = cloud.resolveCloudAutoSelection({ remoteName: 'PS5 Sala', explicitRemoteChoice: false, options: [opt('PS5 Sala', 'c1')] });
  assert.equal(inferred, null);
  const otherName = cloud.resolveCloudAutoSelection({ remoteName: 'PS5 Sala', explicitRemoteChoice: true, options: [opt('PS5 Quarto', 'c2')] });
  assert.equal(otherName, null);
  const hardware = cloud.resolveCloudAutoSelection({ remoteName: '', explicitRemoteChoice: true, options: [opt('A', 'a'), opt('B', 'b', { previously_linked_on_hardware: true })] });
  assert.equal(hardware, null);
});

test('card 350: ambíguo, duplicado ou sem correspondência não seleciona nada', () => {
  assert.equal(cloud.resolveCloudAutoSelection({ remoteName: 'X', explicitRemoteChoice: true, options: [opt('A', 'a'), opt('B', 'b')] }), null);
  assert.equal(cloud.resolveCloudAutoSelection({ remoteName: 'PS5', explicitRemoteChoice: true, options: [opt('PS5', null, { duplicate_name: true }), opt('PS5', null, { duplicate_name: true })] }), null);
  assert.equal(cloud.resolveCloudAutoSelection({ remoteName: 'PS5', explicitRemoteChoice: true, options: [] }), null);
});

test('card 350: telas explicam o passo único e descartam inferência ao trocar de console', () => {
  const native = fs.readFileSync(path.join(__dirname, '../src/components/NativeConnection.tsx'), 'utf8');
  assert.match(native, /nextCloudSelection/);
  assert.match(native, /Usar outro console Cloud/);
  assert.match(native, /feito junto ao salvar/);
  assert.match(native, /nextCloudSelection\(cloudStateRef\.current, event\)/);
  assert.doesNotMatch(native, /Confirmo que <strong>\{selectedCloudOption/);
  assert.doesNotMatch(native, /Marque abaixo para restaurar/);
  const binding = fs.readFileSync(path.join(__dirname, '../src/components/Ps5CloudBinding.tsx'), 'utf8');
  assert.match(binding, /não precisa vincular de novo aqui/);
  const owner = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerConnection.tsx'), 'utf8');
  assert.match(owner, /unifiedInForm=\{needsOption\}/);
});

const E = cloud.CLOUD_SELECTION_EMPTY;
const remote = (name, options, explicit = true) => ({ type: 'remote', remoteName: name, explicit, options });

test('card 350: nome idêntico e único confirma; duplicado (casefold) não confirma', () => {
  const ok = cloud.nextCloudSelection(E, remote('PS5 Sala', [opt('ps5 SALA', 'c1'), opt('Outro', 'c2')]));
  assert.deepEqual({ ...ok }, { optionId: 'c1', confirmed: true, auto: true, manual: false });
  // Backend marca duplicate_name por casefold e não entrega option_id.
  const dup = cloud.nextCloudSelection(E, remote('PS5 Sala', [opt('PS5 Sala', null, { duplicate_name: true }), opt('ps5 sala', null, { duplicate_name: true })]));
  assert.deepEqual({ ...dup }, { ...E });
});

test('card 350: trocar console/rota/conta descarta a inferência', () => {
  const auto = cloud.nextCloudSelection(E, remote('PS5 Sala', [opt('PS5 Sala', 'c1')]));
  // Trocou para console sem correspondência: descarta.
  const other = cloud.nextCloudSelection(auto, remote('PS5 Quarto', [opt('PS5 Sala', 'c1'), opt('PS5 Garagem', 'c3')]));
  assert.deepEqual({ ...other }, { ...E });
  // Rota, conta ou nova consulta: reset.
  assert.deepEqual({ ...cloud.nextCloudSelection(auto, { type: 'reset' }) }, { ...E });
});

test('card 362: "Usar este" no diálogo é a confirmação (sem checkbox) e a escolha manual é preservada', () => {
  const auto = cloud.nextCloudSelection(E, remote('PS5 Sala', [opt('PS5 Sala', 'c1')]));
  const picked = cloud.nextCloudSelection(auto, { type: 'manual_select', optionId: 'c2' });
  assert.deepEqual({ ...picked }, { optionId: 'c2', confirmed: true, auto: false, manual: true });
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: picked.optionId, confirmed: picked.confirmed }) }, { ps5_cloud_option_id: 'c2', ps5_cloud_confirmed: true });
  // Escolha vazia limpa tudo e nada vai no payload.
  const cleared = cloud.nextCloudSelection(picked, { type: 'manual_select', optionId: '' });
  assert.deepEqual({ ...cleared }, { ...E });
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: cleared.optionId, confirmed: cleared.confirmed }) }, {});
  // Escolha manual é preservada se o console remoto muda sem correspondência (NativeConnection faz reset antes ao trocar).
  const kept = cloud.nextCloudSelection(picked, remote('Sem Par', [opt('A', 'a'), opt('B', 'b')]));
  assert.deepEqual({ ...kept }, { ...picked });
});

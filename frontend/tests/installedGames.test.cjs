const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports) {
  const context = { exports: {}, require: (name) => {
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  } };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}

let refreshResult;
let actionPromise;
const jsx = (type, props) => ({ type, props });
const { inventoryNotice, default: InstalledGames } = load('components/owner/InstalledGames.tsx', {
  react: { useEffect() {}, useId: () => 'inventory', useRef: () => ({ current: null }),
    useState: (v) => [typeof v === 'function' ? v() : v, () => {}] },
  'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 1 },
  'lucide-react': {}, '@/lib/gameMetadataAutofill': {}, '@/components/admin/Games': {}, '@/components/TitleCombobox': { default: () => null }, '@/components/ui': {},
  '@/lib/api': { post: async () => refreshResult }, '@/lib/format': {},
  '@/components/admin/common': { useAction: () => ({ run: (fn) => (actionPromise = fn()), busy: false }) },'@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
});

const inv = (result, games = []) => ({ result, games, pending: [] });

test('sucesso com jogos não mostra aviso', () => {
  assert.equal(inventoryNotice(inv('success', [{ id: '1', title: 'GT7' }])), null);
});
test('sucesso sem nenhum jogo do catálogo avisa', () => {
  assert.match(inventoryNotice(inv('success')), /catálogo/);
});
test('vazio, indisponível, inválido e incompleto têm texto próprio e distinto', () => {
  const texts = ['empty', 'unavailable', 'invalid', 'incomplete'].map((r) => inventoryNotice(inv(r)));
  assert.equal(new Set(texts).size, 4);
  texts.forEach((t) => assert.ok(t && t.length > 10));
});
test('resultado desconhecido nunca fica sem aviso', () => {
  assert.ok(inventoryNotice(inv('xyz')));
});

test('card 327: motivo seguro distingue Sony, vínculo e agente', () => {
  for (const [reason, expected] of [['sony_unavailable', /Sony indisponível/],
    ['link_expired', /vínculo do PS App venceu/], ['agent_unavailable', /agente está fora/],
    ['cooldown', /Aguarde/], ['link_changed', /vínculo.*mudou/]]) {
    assert.match(inventoryNotice({ ...inv('unavailable'), reason }), expected);
  }
  assert.doesNotMatch(inventoryNotice({ ...inv('unavailable'), reason: 'SECRET' }), /SECRET/);
});

test('card 327: atualização indisponível recarrega o painel e não anuncia sucesso', async () => {
  refreshResult = { ...inv('unavailable'), reason: 'link_expired' };
  let reloaded = false;
  const tree = InstalledGames({ inventory: inv('unavailable'), scope: 'admin',
    accountId: 'account', consoleId: 'console', onRefreshed: async () => { reloaded = true; } });
  const button = tree.props.children[0].props.children[1];
  assert.equal(button.props.disabled, false);
  button.props.onClick();
  await assert.rejects(actionPromise, /vínculo do PS App venceu/);
  assert.equal(reloaded, true);
});

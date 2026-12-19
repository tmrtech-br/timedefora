const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file) {
  const context = { exports: {}, require: () => ({}) };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, context);
  return context.exports;
}
const { canAdvanceStep2, appLinkBlockReason, step2Items, AGENT_PENDING_MESSAGE } = load('components/owner/step2.ts');
const base = { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: false, ps5_queried: false, can_continue: false };

test('PlayStation App só habilita depois do login Sony testado', () => {
  assert.match(appLinkBlockReason({ status: 'pending' }), /login Sony primeiro/);
  assert.match(appLinkBlockReason({ status: 'linked', sony_tested: false }), /Teste o login Sony/);
  assert.equal(appLinkBlockReason({ status: 'linked', sony_tested: true }), '');
  assert.equal(appLinkBlockReason({ status: 'disabled', sony_tested: true }), 'Conta desativada.');
});

test('Salvar e continuar: tudo validado libera; agente ainda pendente libera o que não depende dele; nunca sem teste/conta', () => {
  assert.equal(canAdvanceStep2(null, 'assigned'), false);
  assert.equal(canAdvanceStep2({ ...base }, 'assigned'), false);                       // agente existe: exige App + PS5
  assert.equal(canAdvanceStep2({ ...base, psapp_linked: true, ps5_queried: true, can_continue: true }, 'assigned'), true);
  assert.equal(canAdvanceStep2({ ...base }, 'pending_team'), true);                     // aguardando a equipe: cadastro segue
  assert.equal(canAdvanceStep2({ ...base }, 'choice_required'), true);
  assert.equal(canAdvanceStep2({ ...base }, 'auto_available'), true);                   // auto-associação falhou (agente offline): não fica preso
  assert.equal(canAdvanceStep2({ ...base, sony_tested: false }, 'auto_available'), false);
  assert.equal(canAdvanceStep2({ ...base }, undefined), false);
  assert.equal(canAdvanceStep2({ ...base, sony_tested: false }, 'pending_team'), false); // Sony sem teste bloqueia sempre
  assert.equal(canAdvanceStep2({ ...base, account_selected: false }, 'pending_team'), false);
  assert.equal(canAdvanceStep2({ ...base, sony_linked: false, sony_tested: false }, 'pending_team'), false);
});

test('lista de pendências e aviso de agente', () => {
  assert.equal(step2Items(base, true).length, 5);      // perfil não exigido (padrão): fora da lista
  assert.equal(step2Items(base, false).length, 3);
  assert.deepEqual(Array.from(step2Items(base, true).filter((i) => !i.done), (i) => i.key), ['psapp', 'ps5']);
  const required = { ...base, profile_required: true };
  assert.equal(step2Items(required, true).length, 6);
  assert.equal(step2Items(required, false).length, 4);
  assert.deepEqual(Array.from(step2Items(required, true).filter((i) => !i.done), (i) => i.key), ['psapp', 'ps5', 'profile']);
  assert.match(AGENT_PENDING_MESSAGE, /A equipe precisa liberar o agente/);
});

test('telas ligam as regras: aviso de agente nas abas 2 e 3, botão do App usa o motivo e avanço usa canAdvanceStep2', () => {
  const read = (f) => fs.readFileSync(path.join(__dirname, '../src/components/owner', f), 'utf8');
  assert.match(read('OwnerPsn.tsx'), /<AgentNotice/);
  assert.match(read('OwnerPsn.tsx'), /appLinkBlockReason\(a\)/);
  assert.match(read('OwnerConnection.tsx'), /<AgentNotice/);
  assert.match(read('OwnerRegistration.tsx'), /canAdvanceStep2\(state\.step2, state\.agent_state\)/);
});

test('console aprovado sem agente: seletor de agente travado nas abas 2 e 3', () => {
  const read = (f) => fs.readFileSync(path.join(__dirname, '../src/components/owner', f), 'utf8');
  assert.match(read('OwnerPsn.tsx'), /locked=\{current\.review_status === 'submitted' \|\| !!current\.approved_at\}/);
  assert.match(read('OwnerConnection.tsx'), /locked=\{locked \|\| !!c\.approved_at\}/);
});

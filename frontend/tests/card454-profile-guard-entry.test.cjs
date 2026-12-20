const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(relPath) {
  const source = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  const context = { exports: {}, require: (name) => { throw new Error(`Unexpected import ${name}`); } };
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  vm.runInNewContext(output, context);
  return context.exports;
}

const {
  requiresExplicitEntry,
  shouldAutoJoinOnLoad,
  canAutoRestoreProfile,
} = loadTs('lib/playerEntry.ts');

test('card 454: aba sem token em sessão com proteção de perfil exige clique explícito', () => {
  const base = {
    tabChecked: true,
    sessionStatus: 'active',
    reservationId: 'res-1',
    profileGuardEnabled: true,
    profilePaused: false,
    token: null,
    myConnection: null,
    sessionConnectionId: 'conn-1',
    duplicateTab: false,
    takenOver: false,
    entryAttempted: false,
  };
  assert.equal(requiresExplicitEntry(base), true);
  assert.equal(shouldAutoJoinOnLoad(base), false);
  assert.equal(canAutoRestoreProfile(base), false);
});

test('card 454: sessão sem proteção de perfil mantém entrada automática para aba sem token (cards 444/455)', () => {
  const state = {
    tabChecked: true,
    sessionStatus: 'active',
    reservationId: 'res-1',
    profileGuardEnabled: false,
    profilePaused: false,
    token: null,
    myConnection: null,
    sessionConnectionId: null,
    duplicateTab: false,
    takenOver: false,
    entryAttempted: false,
  };
  assert.equal(requiresExplicitEntry(state), false);
  assert.equal(shouldAutoJoinOnLoad(state), true);
});

test('card 454: aba duplicada com token mantém substituição da aba anterior mesmo com proteção de perfil', () => {
  const dupActive = {
    tabChecked: true,
    sessionStatus: 'active',
    reservationId: 'res-1',
    profileGuardEnabled: true,
    profilePaused: false,
    token: 'tok-1',
    myConnection: 'conn-1',
    sessionConnectionId: 'conn-1',
    duplicateTab: true,
    takenOver: false,
    entryAttempted: false,
  };
  assert.equal(requiresExplicitEntry(dupActive), false);
  assert.equal(shouldAutoJoinOnLoad(dupActive), true);
  assert.equal(canAutoRestoreProfile(dupActive), false);

  // Perfil interrompido bloqueia entrada automática mesmo em duplicação.
  assert.equal(shouldAutoJoinOnLoad({ ...dupActive, profilePaused: true }), false);
  // Aba duplicada já deslocada não entra sozinha.
  assert.equal(shouldAutoJoinOnLoad({ ...dupActive, takenOver: true }), false);
  // Sem token não entra sozinha mesmo se duplicateTab for true.
  assert.equal(shouldAutoJoinOnLoad({ ...dupActive, token: null }), false);
});

test('card 454: mesma aba com token e conexão válida reconecta e renova perfil normalmente', () => {
  const sameTab = {
    tabChecked: true,
    sessionStatus: 'active',
    reservationId: 'res-1',
    profileGuardEnabled: true,
    profilePaused: false,
    token: 'tok-1',
    myConnection: 'conn-1',
    sessionConnectionId: 'conn-1',
    duplicateTab: false,
    takenOver: false,
    entryAttempted: false,
  };
  assert.equal(requiresExplicitEntry(sameTab), false);
  assert.equal(shouldAutoJoinOnLoad(sameTab), false);
  assert.equal(canAutoRestoreProfile(sameTab), true);

  // Sem connection_id na resposta ainda permite renovação da mesma aba com token.
  assert.equal(canAutoRestoreProfile({ ...sameTab, sessionConnectionId: null }), true);
});

test('card 454: aba sem connection_id correspondente ou deslocada não renova perfil sozinha', () => {
  const base = {
    tabChecked: true,
    sessionStatus: 'active',
    profileGuardEnabled: true,
    token: 'tok-stale',
    myConnection: null,
    sessionConnectionId: 'conn-active',
    duplicateTab: false,
    takenOver: false,
  };
  assert.equal(canAutoRestoreProfile(base), false);
  assert.equal(canAutoRestoreProfile({ ...base, myConnection: 'conn-other' }), false);
  assert.equal(canAutoRestoreProfile({ ...base, myConnection: 'conn-active', takenOver: true }), false);
  assert.equal(canAutoRestoreProfile({ ...base, myConnection: 'conn-active', token: null }), false);
  assert.equal(canAutoRestoreProfile({ ...base, myConnection: 'conn-active', tabChecked: false }), false);
});

test('card 454: página /jogar/[sessionId] aplica as guardas de entrada e renovação de perfil', () => {
  const pageSource = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  assert.match(pageSource, /from '@\/lib\/playerEntry'/);
  assert.match(pageSource, /shouldAutoJoinOnLoad\(/);
  assert.match(pageSource, /canAutoRestoreProfile\(/);
  assert.match(pageSource, /requiresExplicitEntry\(/);
});

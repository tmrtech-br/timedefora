const { test } = require('node:test');
const assert = require('node:assert/strict');

const load = () => import('../src/lib/partnership.mjs');
const NOW = new Date('2027-01-11T17:30:00Z');
const base = { notices_enabled: true, state: 'active', exit_origin: null, history: [] };

test('avisos desligados não mudam o portal', async () => {
  const { partnershipView } = await load();
  assert.equal(partnershipView({ ...base, notices_enabled: false, state: 'paused' }, NOW), null);
  assert.equal(partnershipView(null, NOW), null);
});

test('encerramento sem data mostra que ela ainda não vale', async () => {
  const { partnershipView } = await load();
  assert.equal(partnershipView({ ...base, state: 'exit_requested', exit_origin: 'platform' }, NOW).banner,
    'termination_pending');
  assert.equal(partnershipView({ ...base, state: 'exit_scheduled', exit_origin: 'platform',
    effective_date: '2027-01-20' }, NOW).banner, 'termination');
});

test('pausa conta os dias de 30 e traz o motivo', async () => {
  const { partnershipView } = await load();
  const view = partnershipView({ ...base, state: 'paused', paused_at: '2027-01-11T17:00:00Z',
    pause_until: '2027-02-10T17:00:00Z', history: [{ event: 'paused', reason: 'Revisão',
      occurred_at: '2027-01-11T17:00:00Z' }] }, NOW);
  assert.equal(view.banner, 'paused');
  assert.deepEqual([view.pause.day, view.pause.daysLeft, view.pause.reason], [1, 30, 'Revisão']);
  assert.equal(view.showCard, false);
});

test('encerramento na hora difere do fim do aviso', async () => {
  const { partnershipView } = await load();
  const ended = (actor_role, effective_date = null) => partnershipView({ ...base, state: 'ended',
    history: [{ event: 'ended', actor_role, effective_date, occurred_at: NOW.toISOString() }] }, NOW).banner;
  assert.equal(ended('superadmin'), 'ended_now');
  assert.equal(ended('system', '2027-01-20'), 'ended');
  // Na hora durante saída já datada: o evento carrega a data antiga, mas quem decidiu foi a equipe.
  assert.equal(ended('superadmin', '2027-01-20'), 'ended_now');
});

test('datas: dia puro fica como veio e instante vira Brasília', async () => {
  const { partnershipDay } = await load();
  assert.equal(partnershipDay('2027-01-20'), '20/01/2027');
  assert.equal(partnershipDay('2027-01-21T01:00:00Z'), '20/01/2027');
});

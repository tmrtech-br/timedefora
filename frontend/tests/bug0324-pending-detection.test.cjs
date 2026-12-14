const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');

test('vínculo e detecção orientam a sequência sem prometer reserva imediata', () => {
  const windows = source.slice(source.indexOf('function ConsoleWindows'), source.indexOf('export function ConsoleEditor'));
  assert.match(windows, /1\. Vincule o jogo\. 2\. Em Detectar jogo no console/);
  assert.match(windows, /Aguardando detecção: o vínculo não libera reservas/);
  assert.match(source, /2\. Detecte e aprove cada jogo abaixo/);
  assert.match(windows, /inventário recente/);
});

test('erros de instalação, mapeamento e detecção mantêm a causa informada pela API', () => {
  const fn = source.slice(source.indexOf('function formatAssignmentError'), source.indexOf('function ConsoleWindows'))
    .replace('error: unknown): string', 'error)')
    .replace('error as Partial<ApiError>', 'error');
  const context = { safeErrorMessage: e => e.message, FIELD_LABELS: {} };
  vm.runInNewContext(fn, context);
  for (const message of ['Jogo não instalado no PS5 selecionado desta conta.', 'Código do jogo ainda não mapeado.', 'Detecção pendente neste PS5.']) {
    assert.equal(context.formatAssignmentError({ message }), message);
  }
});

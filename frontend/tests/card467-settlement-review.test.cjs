const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const payoutsSrc = fs.readFileSync(path.join(root, 'src/components/admin/OwnerPayouts.tsx'), 'utf8');
const dashboardSrc = fs.readFileSync(path.join(root, 'src/components/owner/OwnerDashboard.tsx'), 'utf8');

test('Card 467: tela admin de repasses possui revisão com liberar, rejeitar definitivo, motivo e auditoria', () => {
  assert.match(payoutsSrc, /Apurações para revisão/);
  assert.match(payoutsSrc, /\/admin\/owner-payouts\/review/);
  assert.match(payoutsSrc, /\/admin\/owner-payouts\/review\/decisions/);
  assert.match(payoutsSrc, /Liberar apuração/);
  assert.match(payoutsSrc, /Cupom integral \(plataforma paga\)/);
  assert.match(payoutsSrc, /platform_funded/);
  assert.match(payoutsSrc, /Rejeitar apuração/);
  assert.match(payoutsSrc, /confirm_definitive:\s*true/);
  assert.match(payoutsSrc, /expected_version:\s*decision\.item\.version/);
  assert.match(payoutsSrc, /expected_owner_cents:\s*decision\.item\.owner_cents/);
  assert.match(payoutsSrc, /expected_cause:\s*decision\.item\.cause/);
  assert.match(payoutsSrc, /idempotency_key:\s*decision\.idempotencyKey/);
  assert.match(payoutsSrc, /err\.status === 409/);
  assert.match(payoutsSrc, /Confirmo que esta rejeição é definitiva e não poderá ser reaberta/);
  assert.match(payoutsSrc, /Histórico de decisões de revisão/);
});

test('Card 467: dashboard do proprietário exibe mensagem neutra sem expor motivo interno', () => {
  assert.match(dashboardSrc, /settlement_notice/);
  assert.doesNotMatch(dashboardSrc, /hold_reason/);
});

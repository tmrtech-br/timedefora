const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = (rel) => fs.readFileSync(path.join(__dirname, '../src', rel), 'utf8');

test('cadastro e aceite Google exigem declaracao de maioridade 18+', () => {
  const cadastro = src('app/cadastrar/page.tsx');
  assert.match(cadastro, /confirm_adult/);
  assert.match(cadastro, /18 anos ou mais/);
  assert.match(cadastro, /Posso cancelar a qualquer momento/);

  const aceite = src('app/aceite-termos/page.tsx');
  assert.match(aceite, /confirm_adult/);
  assert.match(aceite, /18 anos ou mais/);
  assert.match(aceite, /\/politica-cancelamento/);
});

test('rodape nao anuncia cartao quando pagamento com cartao esta desligado', () => {
  const shell = src('components/AppShell.tsx');
  assert.match(shell, /card_payments_enabled === true && <div className="footer-item"><CreditCard/);
});

test('checkout e sala de espera preservam acesso a politica de cancelamento, direito de arrependimento (art. 49 CDC) e sem contradicao de fila', () => {
  const checkout = src('app/checkout/[id]/page.tsx');
  assert.match(checkout, /href="\/politica-cancelamento"/);
  assert.doesNotMatch(checkout, /Cancelando com pelo menos/);
  assert.doesNotMatch(checkout, /nunca atrasado/i);
  assert.match(checkout, /cardEnabled \? 'é processado' : 'por Pix é processado'/);

  const sessao = src('app/sessoes/[id]/page.tsx');
  assert.match(sessao, /request_kind:\s*requestKind/);
  assert.match(sessao, /Direito de arrependimento \(art\. 49 CDC\)/);
  assert.match(sessao, /requestKind === 'cancellation' && reason\.trim\(\)\.length < 3/);
  assert.match(sessao, /canRequest && <section className="card small">\{cancelSection\}<\/section>/);
});

test('paginas de proprietario e como-funciona nao prometem Pix automatico ou 10 minutos', () => {
  const files = [
    'components/OwnerInventory.tsx',
    'components/StripeOnboarding.tsx',
    'components/owner/MyPayouts.tsx',
    'components/owner/OwnerHelp.tsx',
    'app/alugue-seu-console/page.tsx',
    'app/como-funciona/page.tsx',
  ];
  for (const rel of files) {
    const content = src(rel);
    assert.doesNotMatch(content, /Pix automático/i, `${rel} nao deve prometer Pix automatico`);
    assert.doesNotMatch(content, /Repasse automático/i, `${rel} nao deve prometer repasse automatico`);
    assert.doesNotMatch(content, /10 minutos após o fim/i, `${rel} nao deve prometer 10 minutos apos o fim`);
  }
  assert.match(src('components/StripeOnboarding.tsx'), /prazo vigente após a aprovação vale para repasses pendentes/);
  assert.match(src('components/StripeOnboarding.tsx'), /pelo menos 24 horas/);
  assert.match(src('components/owner/MyPayouts.tsx'), /owner_share_bps/);
  assert.match(src('app/alugue-seu-console/page.tsx'), /autorização comercial da Sony/i);
  assert.doesNotMatch(src('app/como-funciona/page.tsx'), /Pix ou cartão/i);
});

test('assistente de IA e suporte informam uso de IA, minimizacao de dados e FAQ sem contradicao', () => {
  const ai = src('components/AiAssistant.tsx');
  assert.match(ai, /assistente de IA/i);
  assert.match(ai, /Evite enviar senhas, documentos ou comprovantes completos/i);
  assert.match(ai, /atendimento humano/i);

  const suporte = src('app/suporte/page.tsx');
  assert.doesNotMatch(suporte, /nunca é adiado/i);
  assert.match(suporte, /art\. 49 do CDC/);
  assert.match(suporte, /Evite incluir senhas, documentos pessoais ou comprovantes completos/i);
});

test('parametros e modo espectador exibem avisos obrigatorios de governanca', () => {
  const params = src('components/admin/Params.tsx');
  assert.match(params, /supplier_readiness/);
  assert.match(params, /privacy_email/);
  assert.match(params, /dpo_contact/);
  assert.match(params, /owner_payout_sla_text/);
  assert.match(params, /checkout_connection_policy_version/);
  assert.match(params, /ai_send_ticket_attachments_enabled/);

  const spec = src('components/admin/SpectatorSettings.tsx');
  assert.match(spec, /direitos de transmissão dos jogos/i);
  assert.match(spec, /Política de Privacidade/i);
});

test('proprietario legado consegue confirmar 18+ na adesao e renovacao', () => {
  const enrollment = src('components/owner/OwnerEnrollment.tsx');
  assert.match(enrollment, /adult_confirmed === false/);
  assert.match(enrollment, /post\('\/me\/confirm-adult', \{ confirm_adult: true \}\)/);
  assert.match(enrollment, /18 anos ou mais/);
});

test('admin politicas permite editar rascunho e publicar versao revisada', () => {
  const people = src('components/admin/People.tsx');
  assert.match(people, /put\(`\/admin\/policies\/\$\{editing\.id\}`/);
  assert.match(people, /post\(`\/admin\/policies\/\$\{String\(r\.id\)\}\/publish`/);
  assert.match(people, /requires_legal_review/);
  assert.match(people, /MEL-0015-/);
});

test('textos publicos nao prometem confirmacao/reembolso inexistente na fila e informam prazo configurado', () => {
  assert.doesNotMatch(src('app/checkout/[id]/page.tsx'), /pedimos sua confirmação/i);
  assert.doesNotMatch(src('app/suporte/page.tsx'), /pedimos confirmação antes/i);
  assert.match(src('components/StripeOnboarding.tsx'), /prazo vigente após a aprovação vale para repasses pendentes/);
  assert.match(src('components/StripeOnboarding.tsx'), /pelo menos 24 horas/);
  assert.match(src('app/alugue-seu-console/page.tsx'), /repasses pendentes, inclusive de vendas anteriores/i);
  assert.match(src('app/alugue-seu-console/page.tsx'), /pelo menos 24 horas/);
  assert.match(src('components/owner/OwnerHelp.tsx'), /repasses pendentes, inclusive de vendas anteriores/);
});


test('prazo de repasse informa limites e restaura valor ao cancelar', () => {
  const params = src('components/admin/Params.tsx');
  assert.match(params, /Informe um número inteiro de 1 a 30 dias/);
  assert.match(params, /aria-invalid=\{!!payoutError\}/);
  assert.match(params, /pending\?\.key === 'payout_delay_days'\) setPayoutDraft\(null\)/);
});

test('portal do proprietário fica fechado sem o aceite vigente (card 655)', () => {
  const portal = src('app/proprietario/page.tsx');
  assert.match(portal, /terms\.data\?\.is_owner && !terms\.data\.accepted_at\) return <RestrictedPortal/);
  assert.match(portal, /t\.is_owner && t\.accepted_at && \(\s+<OwnerInventory/);
});

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function loadModules() {
  const [digitCode, onboarding] = await Promise.all([
    import('../src/lib/digitCode.mjs'),
    import('../src/lib/stripeOnboarding.mjs'),
  ]);
  return { digitCode, onboarding };
}

test('código de 8 dígitos: colar preenche tudo, Backspace apaga e volta, inválido retorna erro', async () => {
  const { digitCode } = await loadModules();
  const { toSlots, applyPaste, applyBackspace, applyInputChange, fromSlots } = digitCode;

  const pasted = applyPaste(toSlots('', 8), 0, ' 4829-17 36 ');
  assert.equal(pasted.accepted, true);
  assert.deepEqual(pasted.slots, ['4', '8', '2', '9', '1', '7', '3', '6']);
  assert.equal(fromSlots(pasted.slots), '48291736');

  // Backspace na última caixa limpa sem sair dela; segundo Backspace volta para caixa anterior e limpa.
  const bs1 = applyBackspace(pasted.slots, 7);
  assert.deepEqual(bs1.slots, ['4', '8', '2', '9', '1', '7', '3', '']);
  assert.equal(bs1.focusIndex, 7);
  const bs2 = applyBackspace(bs1.slots, 7);
  assert.deepEqual(bs2.slots, ['4', '8', '2', '9', '1', '7', '', '']);
  assert.equal(bs2.focusIndex, 6);

  // Digitar avança para o próximo quadrado.
  const typed = applyInputChange(bs2.slots, 6, '5');
  assert.equal(typed.slots[6], '5');
  assert.equal(typed.focusIndex, 7);

  // Colar texto sem dígitos rejeita sem alterar o valor atual.
  const invalid = applyPaste(pasted.slots, 0, 'sem-numeros!!!');
  assert.equal(invalid.accepted, false);
  assert.deepEqual(invalid.slots, pasted.slots);
});

test('contagem regressiva e mensagens de toast (erro, limite, rede) sem vazar dados sensíveis', async () => {
  const { onboarding } = await loadModules();
  const { formatCountdown, stripeToastForError, stripeToastForSync } = onboarding;

  assert.equal(formatCountdown(45), '45s');
  assert.equal(formatCountdown(60), '1 min');
  assert.equal(formatCountdown(125), '2 min 5s');

  const invalidCode = stripeToastForError({
    status: 403,
    code: 'invalid_confirmation',
    message: 'raw secret acct_123 dono@email.com',
  });
  assert.equal(invalidCode.kind, 'error');
  assert.match(invalidCode.text, /Código inválido ou vencido/);
  assert.equal(invalidCode.text.includes('acct_123'), false);
  assert.equal(invalidCode.text.includes('dono@email.com'), false);
  assert.ok(invalidCode.codeError);

  // 403 sem invalid_confirmation nunca vira "Código inválido ou vencido".
  const unverified = stripeToastForError({
    status: 403,
    code: 'email_not_verified',
    message: 'Confirme seu e-mail para usar recursos pagos.',
  });
  assert.equal(unverified.kind, 'warn');
  assert.match(unverified.text, /Confirme o seu e-mail/i);
  assert.doesNotMatch(unverified.text, /Código inválido/);
  assert.equal(unverified.codeError, undefined);

  const other403 = stripeToastForError({
    status: 403,
    code: 'csrf_failed',
    message: 'Sessão expirada ou CSRF inválido. Recarregue a página.',
  });
  assert.equal(other403.kind, 'error');
  assert.doesNotMatch(other403.text, /Código inválido/);
  assert.match(other403.text, /Sessão expirada/);
  assert.equal(other403.codeError, undefined);

  // 409 diferencia stripe_onboarding_changed de stripe_onboarding_done.
  const changed409 = stripeToastForError({
    status: 409,
    code: 'stripe_onboarding_changed',
    message: 'O cadastro mudou. Tente de novo.',
  });
  assert.equal(changed409.kind, 'warn');
  assert.match(changed409.text, /situação do seu cadastro mudou/);
  assert.doesNotMatch(changed409.text, /já está concluído/);

  const done409 = stripeToastForError({
    status: 409,
    code: 'stripe_onboarding_done',
    message: 'Seu cadastro no Stripe já está concluído.',
  });
  assert.equal(done409.kind, 'info');
  assert.match(done409.text, /já está concluído/);

  // 502 após consumir código orienta pedir NOVO código.
  const stripe502 = stripeToastForError({ status: 502, code: 'stripe_error' });
  assert.equal(stripe502.kind, 'error');
  assert.match(stripe502.text, /novo código/i);

  const limited = stripeToastForError({
    status: 429,
    code: 'rate_limited',
    data: { retry_after: 120 },
  });
  assert.equal(limited.kind, 'warn');
  assert.equal(limited.retryAfter, 120);
  assert.match(limited.text, /2 min/);

  const network = stripeToastForError({ status: 0, code: 'network' });
  assert.equal(network.kind, 'error');
  assert.match(network.text, /Sem conexão/);

  const unknown = stripeToastForError(new Error('SQL syntax error cpf=12345678901'));
  assert.equal(unknown.kind, 'error');
  assert.equal(unknown.text.includes('SQL'), false);
  assert.equal(unknown.text.includes('12345678901'), false);

  assert.equal(stripeToastForSync('active').kind, 'ok');
  assert.equal(stripeToastForSync('restricted').kind, 'warn');
  assert.equal(stripeToastForSync('pending').kind, 'info');
});

test('redirecionamento Stripe trata bloqueio de navegação/popup e recusa URL insegura', async () => {
  const { onboarding } = await loadModules();
  const { isSafeStripeRedirect, openStripeRedirect } = onboarding;

  assert.equal(isSafeStripeRedirect('https://connect.stripe.com/setup/acct_1'), true);
  assert.equal(isSafeStripeRedirect('/recebimentos?stripe=aberto'), true);
  assert.equal(isSafeStripeRedirect('javascript:alert(1)'), false);
  assert.equal(isSafeStripeRedirect('//evil.example/x'), false);

  let assigned = null;
  const ok = openStripeRedirect('https://connect.stripe.com/setup/acct_1', {
    assign(u) { assigned = u; },
  });
  assert.deepEqual(ok, { started: true, blocked: false, invalid: false });
  assert.equal(assigned, 'https://connect.stripe.com/setup/acct_1');

  const blocked = openStripeRedirect('https://connect.stripe.com/setup/acct_1', {
    assign() { throw new Error('blocked'); },
    open() { return null; },
  });
  assert.deepEqual(blocked, { started: false, blocked: true, invalid: false });

  const invalid = openStripeRedirect('javascript:alert(1)', {
    assign() { throw new Error('should not run'); },
  });
  assert.deepEqual(invalid, { started: false, blocked: false, invalid: true });
});

test('resumo unificado mantém um cabeçalho de situação e uma ação principal por vez', async () => {
  const { onboarding } = await loadModules();
  const { computePayoutSummary } = onboarding;

  const ownerNoPixWithStripe = computePayoutSummary({
    showPix: true,
    destination: null,
    stripeEnabled: true,
    stripeStatus: 'pending',
  });
  assert.equal(ownerNoPixWithStripe.kind, 'warn');
  assert.equal(ownerNoPixWithStripe.primaryStep, 'pix');

  const ownerPixWithStripePending = computePayoutSummary({
    showPix: true,
    destination: { kind: 'pix', masked: '••••09' },
    stripeEnabled: true,
    stripeStatus: 'pending',
  });
  assert.equal(ownerPixWithStripePending.kind, 'warn');
  assert.equal(ownerPixWithStripePending.primaryStep, 'stripe');

  const ownerAllReady = computePayoutSummary({
    showPix: true,
    destination: { kind: 'pix', masked: '••••09' },
    stripeEnabled: true,
    stripeStatus: 'active',
  });
  assert.equal(ownerAllReady.kind, 'ok');
  assert.equal(ownerAllReady.primaryStep, 'none');

  const streamerPending = computePayoutSummary({
    showPix: false,
    destination: null,
    stripeEnabled: true,
    stripeStatus: 'pending',
  });
  assert.equal(streamerPending.kind, 'warn');
  assert.equal(streamerPending.primaryStep, 'stripe');

  // Erro ao carregar Pix ou Stripe nunca pode informar "Tudo certo" / kind ok.
  const pixFailed = computePayoutSummary({
    showPix: true,
    destination: null,
    stripeEnabled: true,
    stripeStatus: 'pending',
    pixError: true,
  });
  assert.notEqual(pixFailed.kind, 'ok');
  assert.doesNotMatch(pixFailed.text, /Tudo certo|Tudo pronto/);

  const stripeFailed = computePayoutSummary({
    showPix: true,
    destination: { kind: 'pix', masked: '••••09' },
    stripeEnabled: false,
    stripeStatus: null,
    stripeError: true,
  });
  assert.notEqual(stripeFailed.kind, 'ok');
  assert.doesNotMatch(stripeFailed.text, /Tudo certo|Tudo pronto/);
});

test('componentes usam DigitCodeField (8 dígitos, one-time-code), toast sem duplicar Pix e guardas do parecer RV-861', () => {
  const onboardingSrc = fs.readFileSync(path.join(__dirname, '..', 'src/components/StripeOnboarding.tsx'), 'utf8');
  const ownerSrc = fs.readFileSync(path.join(__dirname, '..', 'src/components/OwnerInventory.tsx'), 'utf8');
  const pageSrc = fs.readFileSync(path.join(__dirname, '..', 'src/app/recebimentos/page.tsx'), 'utf8');
  const docsSrc = fs.readFileSync(path.join(__dirname, '..', '..', 'docs/card597-stripe-teste.md'), 'utf8');

  assert.match(onboardingSrc, /<DigitCodeField/);
  assert.match(onboardingSrc, /length=\{8\}/);
  assert.match(onboardingSrc, /autoComplete="one-time-code"/);
  assert.match(onboardingSrc, /focusSignal=/);
  assert.match(onboardingSrc, /Abrindo o Stripe\.\.\./);
  assert.match(onboardingSrc, /openingRef\.current/);
  assert.match(onboardingSrc, /from '@\/components\/Toaster'/);
  assert.match(onboardingSrc, /Como você recebe/);
  assert.match(ownerSrc, /Como você recebe/);
  assert.match(ownerSrc, /<StripeOnboardingStep/);
  assert.match(pageSrc, /<PayoutSetup/);

  // RV-861 #1: showPix só para owner que não é equipe.
  assert.match(pageSrc, /!isStaff\(me\)/);
  // RV-861 #4: PayoutForm já exibe "Chave Pix salva." — onSaved não pode duplicar toast.
  assert.doesNotMatch(onboardingSrc, /toast\([^)]*Chave Pix salva/);
  assert.doesNotMatch(ownerSrc, /toast\([^)]*Chave Pix salva/);
  // RV-861 B3/B4: falha no destino Pix ou Stripe renderiza BlockError no passo sem esconder o outro.
  assert.match(ownerSrc, /BlockError/);
  // RV-861 B6: docs atualizados para "Como você recebe".
  assert.doesNotMatch(docsSrc, /Onde receber/);
  assert.match(docsSrc, /Como você recebe/);
});

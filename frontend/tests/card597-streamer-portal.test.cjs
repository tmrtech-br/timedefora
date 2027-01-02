const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function loadHelper() {
  return import('../src/lib/streamerPortal.mjs');
}

test('S3: perfis, menus do portal, entrada única na barra lateral e sem piscar durante carregamento (B3/B10)', async () => {
  const { resolvePortalProfile, portalMenuItems, sidebarPortalEntry } = await loadHelper();

  assert.equal(resolvePortalProfile({ roles: ['client'], isStreamer: true }), 'streamer');
  assert.equal(resolvePortalProfile({ roles: ['client', 'owner'], isStreamer: false }), 'owner');
  assert.equal(resolvePortalProfile({ roles: ['client', 'owner'], isStreamer: true }), 'dual');
  assert.equal(resolvePortalProfile({ roles: ['admin'], isStreamer: true, staff: true }), 'staff');
  assert.equal(resolvePortalProfile({ roles: ['superadmin'], staff: true, superadmin: true }), 'owner');
  assert.equal(resolvePortalProfile({ roles: ['client'], isStreamer: false }), 'none');

  assert.deepEqual(
    portalMenuItems('streamer').map((m) => m.label),
    ['Resumo cupons', 'Valor retido', 'Configurações de recebimento', 'Suporte'],
  );
  assert.deepEqual(
    portalMenuItems('owner').map((m) => m.label),
    ['Resumo aluguel', 'Cadastro', 'Valor retido', 'Configurações de recebimento', 'Suporte', 'Ajuda'],
  );
  assert.deepEqual(
    portalMenuItems('dual').map((m) => m.label),
    ['Resumo', 'Cadastro', 'Valor retido', 'Configurações de recebimento', 'Suporte', 'Ajuda'],
  );

  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client'], isStreamer: true }),
    { href: '/streamer', label: 'Portal do streamer', kind: 'streamer' },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client', 'owner'], isStreamer: false }),
    { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client', 'owner'], isStreamer: true }),
    { href: '/proprietario', label: 'Meu portal', kind: 'dual', also: ['/streamer'] },
  );
  assert.deepEqual(
    sidebarPortalEntry({ roles: ['client'], isStreamer: false }),
    { href: '/alugue-seu-console', label: 'Alugue seu console', kind: 'cta' },
  );
  // B10: enquanto /streamer/access carrega para cliente sem owner, não pisca "Alugue seu console".
  assert.equal(sidebarPortalEntry({ roles: ['client'], isStreamer: false, streamerPending: true }), null);
  assert.equal(sidebarPortalEntry({ roles: ['admin'], isStreamer: true, staff: true }), null);
});

test('S4: real, teste e indefinida nunca são somados e PDF inclui saldos atuais, totais, sem filtro de período e líquido combinado (M2/M5/B8)', async () => {
  const {
    availableOrigins,
    pickDefaultOrigin,
    buildDailySeries,
    buildEarningsSeries,
    groupByStatus,
    groupByGame,
    formatPayoutDate,
    buildStreamerPdfTables,
  } = await loadHelper();

  const summary = {
    totais: {
      real: { disponivel_centavos: 1500, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 300, retido_centavos: 200, enviado_centavos: 5000 },
      teste: { disponivel_centavos: 9900, aguardando_7_dias_centavos: 1200, aguardando_24_horas_centavos: 0, retido_centavos: 800, enviado_centavos: 4400 },
      indefinida: { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 },
    },
    cupom: { code: 'LIVEMARIA', commission_bps: 1000, usos: { real: 5, teste: 12, indefinida: 0 } },
    por_dia: [
      { origem: 'real', dia: '2026-12-28', quantidade: 2, centavos: 600 },
      { origem: 'teste', dia: '2026-12-28', quantidade: 4, centavos: 1900 },
    ],
    por_mes: [
      { origem: 'real', mes: '2025-01', quantidade: 1, centavos: 300 },
      { origem: 'real', mes: '2026-12', quantidade: 2, centavos: 600 },
    ],
    por_jogo: [
      { origem: 'real', jogo: 'GTA V', quantidade: 2, centavos: 600 },
      { origem: 'teste', jogo: 'GTA V', quantidade: 4, centavos: 1900 },
    ],
    por_situacao: [
      { origem: 'real', situacao: 'liberada', quantidade: 2, centavos: 600 },
      { origem: 'teste', situacao: 'retida', quantidade: 4, centavos: 1900 },
    ],
  };

  assert.deepEqual(availableOrigins(summary), ['real', 'teste']);
  assert.equal(pickDefaultOrigin(summary, null), 'real');
  assert.equal(pickDefaultOrigin(summary, 'teste'), 'teste');

  const realDaily = buildDailySeries(summary.por_dia, 'real', '2026-12-28', '2026-12-29');
  assert.deepEqual(realDaily, [
    { day: '2026-12-28', quantidade: 2, centavos: 600 },
    { day: '2026-12-29', quantidade: 0, centavos: 0 },
  ]);

  // B7: período > 400 dias preserva os dias mais recentes no diário e agrupa por mês em buildEarningsSeries.
  const longDaily = buildDailySeries(summary.por_dia, 'real', '2025-01-01', '2026-12-29');
  assert.equal(longDaily.length, 400);
  assert.equal(longDaily[longDaily.length - 1].day, '2026-12-29');
  const monthly = buildEarningsSeries(summary, 'real', '2025-01-01', '2026-12-29');
  assert.equal(monthly.mode, 'monthly');
  assert.deepEqual(monthly.points.map((p) => p.label), ['01/2025', '12/2026']);

  const testGames = groupByGame(summary.por_jogo, 'teste');
  assert.deepEqual(testGames, [{ label: 'GTA V', value: 1900, quantidade: 4 }]);
  assert.deepEqual(groupByStatus(summary.por_situacao, 'real').map((x) => [x.key, x.value]), [['liberada', 2]]);

  // M5: Pix usa data pura sem hora e sem voltar 1 dia por UTC-3.
  assert.equal(formatPayoutDate('2026-12-21T00:00:00+00:00', 'pix', () => '20/12/2026 21:00'), '21/12/2026');
  assert.equal(formatPayoutDate('2026-12-21T13:00:00+00:00', 'stripe', () => '21/12/2026 10:00'), '21/12/2026 10:00');

  const dualPayout = {
    data: '2026-12-28T13:00:00+00:00',
    tipo: 'stripe',
    lote: '2026-12-28T13:00:00+00:00',
    enviado_centavos: 3000,
    abatido_centavos: 1200,
    retido_centavos: 0,
    liquido_transferencia_centavos: 5800,
    abatimento_compartilhado: true,
    situacao: 'enviado',
    origem: 'teste',
  };
  const pixPayout = {
    data: '2026-12-21T00:00:00+00:00',
    tipo: 'pix',
    lote: null,
    enviado_centavos: 1500,
    abatido_centavos: 0,
    retido_centavos: 0,
    liquido_transferencia_centavos: null,
    abatimento_compartilhado: false,
    situacao: 'enviado',
    origem: 'real',
  };

  const pdfTables = buildStreamerPdfTables({
    balanceSummary: summary,
    periodSummary: summary,
    salesItems: [],
    salesTotal: 84,
    payoutItems: [dualPayout, pixPayout],
    payoutsTotal: 2,
    formatDateTime: (v) => `DT:${v}`,
  });
  assert.equal(pdfTables[0].title, 'Resumo (Real — saldos atuais)');
  assert.equal(pdfTables[1].title, 'Resumo (Teste — saldos atuais)');
  assert.match(String(pdfTables[0].rows[0][1]), /15,00/);
  assert.match(String(pdfTables[1].rows[0][1]), /99,00/);
  assert.equal(pdfTables[2].title, 'Vendas com cupom (0 de 84)');
  assert.match(pdfTables[3].title, /sem filtro de período/);
  // B8: PDF inclui Líquido da transferência combinada.
  assert.match(String(pdfTables[3].rows[0][5]), /Líquido da transferência combinada.*58,00/);
  // M5: data Pix no PDF sem hora.
  assert.equal(pdfTables[3].rows[1][0], '21/12/2026');
});

test('S4: aviso de Stripe retido só para origem teste (B6), filtros de período e abatimento compartilhado', async () => {
  const {
    hasAnyHeldForStripeWarning,
    resolvePeriodDates,
    payoutOffsetDisplay,
    formatCommissionPercent,
  } = await loadHelper();

  const empty = { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 };
  const heldTest = { totais: { real: empty, teste: { ...empty, retido_centavos: 750 }, indefinida: empty } };
  const heldRealOnly = { totais: { real: { ...empty, retido_centavos: 750 }, teste: empty, indefinida: empty } };

  assert.equal(hasAnyHeldForStripeWarning(heldTest, { enabled: true, status: 'pending' }), true);
  assert.equal(hasAnyHeldForStripeWarning(heldTest, { enabled: true, status: 'restricted' }), true);
  assert.equal(hasAnyHeldForStripeWarning(heldTest, { enabled: true, status: 'active' }), false);
  assert.equal(hasAnyHeldForStripeWarning(heldTest, { enabled: false, status: null }), false);
  // B6: retido em real (Pix) não dispara aviso de conta Stripe.
  assert.equal(hasAnyHeldForStripeWarning(heldRealOnly, { enabled: true, status: 'pending' }), false);

  const ref = new Date('2026-12-29T15:00:00Z');
  assert.deepEqual(resolvePeriodDates('30d', ref), { de: '2026-11-30', ate: '2026-12-29' });
  assert.deepEqual(resolvePeriodDates('this_month', ref), { de: '2026-12-01', ate: '2026-12-29' });
  assert.deepEqual(resolvePeriodDates('last_month', ref), { de: '2026-11-01', ate: '2026-11-30' });
  assert.deepEqual(resolvePeriodDates('all', ref), { de: '', ate: '' });
  assert.deepEqual(resolvePeriodDates('custom', ref, '2026-12-10', '2026-12-20'), { de: '2026-12-10', ate: '2026-12-20' });

  const dualRow = payoutOffsetDisplay({
    enviado_centavos: 3000,
    abatido_centavos: 1200,
    liquido_transferencia_centavos: 5800,
    abatimento_compartilhado: true,
  });
  assert.match(dualRow.sentLabel, /30,00/);
  assert.equal(dualRow.sentNote, 'Bruto de cupons');
  assert.match(dualRow.offsetLabel, /12,00/);
  assert.equal(dualRow.sharedLabel, 'Abatido no lote (aluguel e cupons juntos)');
  assert.match(dualRow.netLabel, /58,00/);

  const soloRow = payoutOffsetDisplay({
    enviado_centavos: 1800,
    abatido_centavos: 500,
    liquido_transferencia_centavos: 1800,
    abatimento_compartilhado: false,
  });
  assert.match(soloRow.sentLabel, /18,00/);
  assert.equal(soloRow.sentNote, null);
  assert.equal(soloRow.sharedLabel, null);

  assert.equal(formatCommissionPercent(1000), '10%');
  assert.equal(formatCommissionPercent(1250), '12,5%');
});

test('S3/S4: isolamento do portal, saldos sem filtro (M1), tabela acessível (M3), Pix neutro (M4) e helpers em uso (B3)', () => {
  const root = path.resolve(__dirname, '..');
  const streamerPortalSrc = fs.readFileSync(path.join(root, 'src/components/streamer/StreamerPortal.tsx'), 'utf8');
  const streamerDashSrc = fs.readFileSync(path.join(root, 'src/components/streamer/StreamerDashboard.tsx'), 'utf8');
  const ownerDashSrc = fs.readFileSync(path.join(root, 'src/components/owner/OwnerDashboard.tsx'), 'utf8');
  const stripeSrc = fs.readFileSync(path.join(root, 'src/components/StripeOnboarding.tsx'), 'utf8');
  const appShellSrc = fs.readFileSync(path.join(root, 'src/components/AppShell.tsx'), 'utf8');
  const recebimentosSrc = fs.readFileSync(path.join(root, 'src/app/recebimentos/page.tsx'), 'utf8');

  assert.doesNotMatch(streamerPortalSrc, /\/owner\/consoles|\/owner\/psn-accounts|OwnerConsoles|OwnerHelp/);
  assert.match(streamerPortalSrc, /defaultSubject="Portal do streamer"/);
  assert.match(ownerDashSrc, /<MyPayouts title="Meus repasses do aluguel"/);
  assert.doesNotMatch(stripeSrc, /<MyPayouts/);
  assert.doesNotMatch(stripeSrc, /Seus repasses ficam no fim do/);
  // S2b: Configurações de recebimento consulta /streamer/pix (sem texto antigo "Cadastrada pela equipe Time de Fora").
  assert.match(stripeSrc, /'\/streamer\/pix'/);
  assert.doesNotMatch(stripeSrc, /Cadastrada pela equipe Time de Fora/);
  // M1: busca /streamer/summary sem de/ate para saldos.
  assert.match(streamerDashSrc, /useApi<StreamerSummary>\('\/streamer\/summary'/);
  // M3: alternativa em tabela para o gráfico de linha.
  assert.match(streamerDashSrc, /Ver em tabela/);
  // N3: skeleton enquanto gráficos do período carregam.
  assert.match(streamerDashSrc, /Carregando gráficos do período/);
  // N4: dica do KPI Retido não mistura contagem de aguardando quando retido é zero.
  assert.doesNotMatch(streamerDashSrc, /balanceHeldCount/);
  // B3: AppShell e recebimentos usam os helpers reais.
  assert.match(appShellSrc, /sidebarPortalEntry\(/);
  assert.match(recebimentosSrc, /resolvePortalProfile\(/);
  // N2: perfil duplo preserva chamado aberto independente do assunto anterior.
  const ownerInvSrc = fs.readFileSync(path.join(root, 'src/components/OwnerInventory.tsx'), 'utf8');
  assert.match(ownerInvSrc, /matchSubjects=\{isDual \? \['Portal do proprietário', 'Meu portal', 'Portal do streamer'\] : undefined\}/);
  // PR #878 contrato final: dívida, reversão, data_pix, data de venda sem hora e tratamento de 429 na exportação.
  assert.match(streamerDashSrc, /debtNotice\(/);
  assert.match(streamerDashSrc, /formatSaleDate\(/);
  assert.match(streamerDashSrc, /r\.data_pix/);
  assert.match(streamerDashSrc, /revertido_centavos/);
  assert.match(streamerDashSrc, /formatExportError\(/);
});

test('PR #878 contrato: dívida (separada/compartilhada), reversão nos repasses, data_pix pura, data de venda sem hora e HTTP 429 na exportação', async () => {
  const {
    originHasData,
    debtNotice,
    formatSaleDate,
    formatPayoutDate,
    buildStreamerPdfTables,
    formatExportError,
  } = await loadHelper();

  const empty = { disponivel_centavos: 0, aguardando_7_dias_centavos: 0, aguardando_24_horas_centavos: 0, retido_centavos: 0, enviado_centavos: 0 };

  // Dívida sozinha torna a origem visível sem misturar origens.
  const debtOnlySummary = {
    totais: { real: empty, teste: { ...empty, divida_centavos: 450 }, indefinida: empty },
    divida_compartilhada: false,
    cupom: null,
    por_dia: [],
    por_mes: [],
    por_jogo: [],
    por_situacao: [],
  };
  assert.equal(originHasData(debtOnlySummary, 'teste'), true);
  assert.equal(originHasData(debtOnlySummary, 'real'), false);

  const soloDebt = debtNotice(debtOnlySummary, 'teste');
  assert.ok(soloDebt);
  assert.equal(soloDebt.cents, 450);
  assert.equal(soloDebt.shared, false);
  assert.match(soloDebt.title, /Dívida em aberto \(Teste\): R\$\s*4,50/);
  assert.doesNotMatch(soloDebt.title, /compartilhada/i);
  assert.equal(debtNotice(debtOnlySummary, 'real'), null);

  const sharedDebt = debtNotice({ ...debtOnlySummary, divida_compartilhada: true }, 'teste');
  assert.ok(sharedDebt);
  assert.equal(sharedDebt.shared, true);
  assert.match(sharedDebt.title, /compartilhada entre aluguel e cupons/);
  assert.match(sharedDebt.detail, /aluguel e cupons juntos/);

  // Data de venda em meia-noite de Fortaleza (2027-01-01T03:00:00+00:00) mostra apenas DD/MM/AAAA, sem 00:00.
  assert.equal(formatSaleDate('2027-01-01T03:00:00+00:00'), '01/01/2027');
  assert.equal(formatSaleDate('2026-12-29T15:00:00Z'), '29/12/2026');
  assert.equal(formatSaleDate('2026-12-31'), '31/12/2026');

  // data_pix pura tem prioridade no repasse Pix (e fallback seguro para data em Fortaleza).
  assert.equal(
    formatPayoutDate('2027-01-01T03:00:00+00:00', 'pix', () => '01/01/2027 00:00', '2027-01-01'),
    '01/01/2027',
  );
  assert.equal(
    formatPayoutDate('2027-01-01T03:00:00+00:00', 'pix', () => '01/01/2027 00:00', null),
    '01/01/2027',
  );
  assert.equal(
    formatPayoutDate('2026-12-28T13:00:00+00:00', 'stripe', () => '28/12/2026 10:00', null),
    '28/12/2026 10:00',
  );

  // PDF inclui Dívida em aberto, Revertido, data_pix pura e data de venda sem hora.
  const pdfTables = buildStreamerPdfTables({
    balanceSummary: { ...debtOnlySummary, divida_compartilhada: true },
    periodSummary: { ...debtOnlySummary, divida_compartilhada: true },
    salesItems: [
      { data: '2027-01-01T03:00:00+00:00', jogo: 'GTA V', cupom: 'LIVEMARIA', comissao_centavos: 300, origem: 'teste', situacao: 'enviada', motivo: null },
    ],
    salesTotal: 1,
    payoutItems: [
      {
        data: '2026-12-28T13:00:00+00:00',
        data_pix: null,
        tipo: 'stripe',
        lote: '2026-12-28T13:00:00+00:00',
        enviado_centavos: 3000,
        abatido_centavos: 0,
        retido_centavos: 0,
        revertido_centavos: 1000,
        liquido_transferencia_centavos: 3000,
        abatimento_compartilhado: false,
        situacao: 'enviado',
        origem: 'teste',
      },
      {
        data: '2027-01-01T03:00:00+00:00',
        data_pix: '2027-01-01',
        tipo: 'pix',
        lote: null,
        enviado_centavos: 1500,
        abatido_centavos: 0,
        retido_centavos: 0,
        revertido_centavos: 0,
        liquido_transferencia_centavos: null,
        abatimento_compartilhado: false,
        situacao: 'enviado',
        origem: 'real',
      },
    ],
    payoutsTotal: 2,
    formatDateTime: (v) => `DT:${v}`,
  });
  const debtRow = pdfTables[0].rows.find((row) => String(row[0]).includes('Dívida em aberto'));
  assert.ok(debtRow);
  assert.match(String(debtRow[0]), /compartilhada/);
  assert.match(String(debtRow[1]), /4,50/);
  assert.equal(pdfTables[1].rows[0][0], '01/01/2027');
  assert.equal(pdfTables[2].headers[7], 'Revertido');
  assert.match(String(pdfTables[2].rows[0][7]), /10,00/);
  assert.equal(pdfTables[2].rows[1][0], '01/01/2027');
  assert.equal(pdfTables[2].rows[1][7], '—');

  // HTTP 429 na exportação (PDF/CSV) respeita Retry-After.
  const err429Sec = formatExportError({ status: 429, code: 'rate_limited', data: { retry_after: 45 } }, 'PDF');
  assert.equal(err429Sec.kind, 'warn');
  assert.equal(err429Sec.retryAfter, 45);
  assert.match(err429Sec.text, /Aguarde 45 segundos/i);

  const err429Min = formatExportError({ status: 429, data: { retry_after: 120 } }, 'CSV');
  assert.equal(err429Min.kind, 'warn');
  assert.equal(err429Min.retryAfter, 120);
  assert.match(err429Min.text, /CSV.*Aguarde 2 minutos/i);

  const err429NoRetry = formatExportError({ status: 429 }, 'PDF');
  assert.equal(err429NoRetry.kind, 'warn');
  assert.equal(err429NoRetry.retryAfter, null);
  assert.match(err429NoRetry.text, /Aguarde alguns instantes/i);

  const err500 = formatExportError({ status: 500 }, 'PDF');
  assert.equal(err500.kind, 'error');
  assert.match(err500.text, /Não foi possível gerar o PDF/i);
});

test('S2 final na main: disponivel_bruto, divida_em_aberto, abatimento_proximo_lote e aviso_abatimento', async () => {
  const { originHasData, debtNotice, buildStreamerPdfTables } = await loadHelper();

  const empty = {
    disponivel_centavos: 0,
    disponivel_bruto: 0,
    aguardando_7_dias_centavos: 0,
    aguardando_24_horas_centavos: 0,
    retido_centavos: 0,
    enviado_centavos: 0,
    divida_em_aberto: 0,
  };
  const serverNotice = 'A dívida é compartilhada com o aluguel e pode ser abatida no próximo lote, conforme o valor disponível.';
  const summary = {
    totais: {
      real: { ...empty, disponivel_centavos: 0, disponivel_bruto: 2500 },
      teste: { ...empty, disponivel_centavos: 900, disponivel_bruto: 900, divida_em_aberto: 600 },
      indefinida: empty,
    },
    divida_compartilhada: true,
    abatimento_proximo_lote: true,
    aviso_abatimento: serverNotice,
    cupom: null,
    por_dia: [],
    por_mes: [],
    por_jogo: [],
    por_situacao: [],
  };

  assert.equal(originHasData(summary, 'real'), true);
  assert.equal(originHasData(summary, 'teste'), true);
  assert.equal(originHasData(summary, 'indefinida'), false);

  const debt = debtNotice(summary, 'teste');
  assert.ok(debt);
  assert.equal(debt.cents, 600);
  assert.equal(debt.shared, true);
  assert.equal(debt.nextBatchOffset, true);
  assert.equal(debt.detail, serverNotice);
  assert.equal(debtNotice(summary, 'real'), null);

  const pdfTables = buildStreamerPdfTables({
    balanceSummary: summary,
    periodSummary: summary,
    salesItems: [],
    salesTotal: 0,
    payoutItems: [],
    payoutsTotal: 0,
    formatDateTime: (v) => String(v),
  });
  assert.match(String(pdfTables[0].rows[0][1]), /25,00/);
  const testeDebtRow = pdfTables[1].rows.find((row) => String(row[0]).includes('Dívida em aberto'));
  assert.ok(testeDebtRow);
  assert.match(String(testeDebtRow[1]), /6,00/);

  const dashSrc = fs.readFileSync(path.join(path.resolve(__dirname, '..'), 'src/components/streamer/StreamerDashboard.tsx'), 'utf8');
  assert.match(dashSrc, /disponivel_bruto/);
  assert.match(dashSrc, /abatimento_proximo_lote/);
});

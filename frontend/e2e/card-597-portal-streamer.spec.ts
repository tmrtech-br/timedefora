import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const CAPTURES_DIR = process.env.CARD597_CAPTURES_DIR || '';
const capturePath = (name: string) => (CAPTURES_DIR ? path.join(CAPTURES_DIR, name) : '');

const TERMS_ACCEPTED = {
  id: 't1',
  version: '1.0-rascunho',
  title: 'Termos do Streamer',
  text_hash: 'a'.repeat(64),
  body: 'Introdução.\n\n## 1. Comissão\nTexto.',
  accepted_at: '2026-12-20T12:00:00Z',
};

const SUMMARY_DATA = {
  totais: {
    real: {
      disponivel_centavos: 3180,
      disponivel_bruto: 3180,
      aguardando_7_dias_centavos: 2460,
      aguardando_24_horas_centavos: 0,
      retido_centavos: 750,
      enviado_centavos: 13140,
      divida_centavos: 0,
      divida_em_aberto: 0,
    },
    teste: {
      disponivel_centavos: 900,
      disponivel_bruto: 900,
      aguardando_7_dias_centavos: 400,
      aguardando_24_horas_centavos: 0,
      retido_centavos: 300,
      enviado_centavos: 6200,
      divida_centavos: 450,
      divida_em_aberto: 450,
    },
    indefinida: {
      disponivel_centavos: 0,
      disponivel_bruto: 0,
      aguardando_7_dias_centavos: 0,
      aguardando_24_horas_centavos: 0,
      retido_centavos: 0,
      enviado_centavos: 0,
      divida_centavos: 0,
      divida_em_aberto: 0,
    },
  },
  divida_compartilhada: false,
  abatimento_proximo_lote: true,
  aviso_abatimento: 'A dívida pode ser abatida no próximo lote, conforme o valor disponível.',
  cupom: { code: 'LIVEMARIA', commission_bps: 1000, usos: { real: 84, teste: 7, indefinida: 0 } },
  por_dia: [
    { origem: 'real', dia: '2026-12-27', quantidade: 3, centavos: 1200 },
    { origem: 'real', dia: '2026-12-28', quantidade: 4, centavos: 1850 },
    { origem: 'real', dia: '2026-12-29', quantidade: 2, centavos: 900 },
    { origem: 'teste', dia: '2026-12-29', quantidade: 2, centavos: 900 },
  ],
  por_mes: [{ origem: 'real', mes: '2026-12', quantidade: 9, centavos: 3950 }],
  por_jogo: [
    { origem: 'real', jogo: 'Rainbow Six Siege', quantidade: 4, centavos: 1800 },
    { origem: 'real', jogo: 'GTA V', quantidade: 3, centavos: 1250 },
    { origem: 'teste', jogo: 'EA FC 25', quantidade: 2, centavos: 900 },
  ],
  por_situacao: [
    { origem: 'real', situacao: 'enviada', quantidade: 5, centavos: 2200 },
    { origem: 'real', situacao: 'liberada', quantidade: 2, centavos: 850 },
    { origem: 'real', situacao: 'retida', quantidade: 2, centavos: 750 },
    { origem: 'real', situacao: 'cancelada', quantidade: 1, centavos: 0 },
    { origem: 'teste', situacao: 'retida', quantidade: 1, centavos: 300 },
  ],
};

const SALES_PAGE_1 = {
  itens: [
    { data: '2026-12-29T03:00:00+00:00', jogo: 'Rainbow Six Siege', cupom: 'LIVEMARIA', comissao_centavos: 150, origem: 'real', situacao: 'liberada', motivo: null },
    { data: '2026-12-29T03:00:00+00:00', jogo: 'GTA V', cupom: 'LIVEMARIA', comissao_centavos: 300, origem: 'real', situacao: 'retida', motivo: 'Comissão em análise.' },
    { data: '2026-12-28T03:00:00+00:00', jogo: 'Rainbow Six Siege', cupom: 'LIVEMARIA', comissao_centavos: 450, origem: 'real', situacao: 'retida', motivo: 'Aguardando liberação.' },
    { data: '2026-12-28T03:00:00+00:00', jogo: 'EA FC 25', cupom: 'LIVEMARIA', comissao_centavos: 210, origem: 'teste', situacao: 'enviada', motivo: null },
    { data: '2026-12-28T03:00:00+00:00', jogo: 'EA FC 25', cupom: 'LIVEMARIA', comissao_centavos: 300, origem: 'teste', situacao: 'retida', motivo: 'Aguardando o prazo de 7 dias.' },
  ],
  pagina: 1,
  limite: 25,
  total: 30,
};

const SALES_PAGE_2 = {
  itens: [
    { data: '2026-12-20T03:00:00+00:00', jogo: 'Hogwarts Legacy', cupom: 'LIVEMARIA', comissao_centavos: 420, origem: 'real', situacao: 'enviada', motivo: null },
  ],
  pagina: 2,
  limite: 25,
  total: 30,
};

const PAYOUTS_SOLO = {
  itens: [
    {
      data: '2026-12-28T13:00:00Z',
      data_pix: null,
      tipo: 'stripe',
      lote: '2026-12-28T13:00:00Z',
      enviado_centavos: 6240,
      abatido_centavos: 500,
      retido_centavos: 0,
      revertido_centavos: 1000,
      liquido_transferencia_centavos: 6240,
      abatimento_compartilhado: false,
      situacao: 'enviado',
      origem: 'teste',
    },
    {
      data: '2026-12-21T03:00:00+00:00',
      data_pix: '2026-12-21',
      tipo: 'pix',
      lote: null,
      enviado_centavos: 4890,
      abatido_centavos: 0,
      retido_centavos: 0,
      revertido_centavos: 0,
      liquido_transferencia_centavos: null,
      abatimento_compartilhado: false,
      situacao: 'enviado',
      origem: 'real',
    },
  ],
  pagina: 1,
  limite: 25,
  total: 26,
};

const PAYOUTS_DUAL = {
  itens: [
    {
      data: '2026-12-28T13:00:00Z',
      data_pix: null,
      tipo: 'stripe',
      lote: '2026-12-28T13:00:00Z',
      enviado_centavos: 3000,
      abatido_centavos: 1200,
      retido_centavos: 0,
      revertido_centavos: 700,
      liquido_transferencia_centavos: 5800,
      abatimento_compartilhado: true,
      situacao: 'enviado',
      origem: 'teste',
    },
    {
      data: '2026-12-21T03:00:00+00:00',
      data_pix: '2026-12-21',
      tipo: 'pix',
      lote: null,
      enviado_centavos: 4890,
      abatido_centavos: 0,
      retido_centavos: 0,
      revertido_centavos: 0,
      liquido_transferencia_centavos: null,
      abatimento_compartilhado: false,
      situacao: 'enviado',
      origem: 'real',
    },
  ],
  pagina: 1,
  limite: 25,
  total: 2,
};

const OWNER_REPORT = {
  date_from: '2026-11-30',
  date_to: '2026-12-29',
  consoles: [{ id: 'c1', name: 'PS5 Sala' }],
  rows: [
    {
      code: 'RES-101',
      status: 'completed',
      minutes: 60,
      total_cents: 2500,
      starts_at: '2026-12-28T18:00:00Z',
      game: 'GTA V',
      console: 'PS5 Sala',
      day: '2026-12-28',
      seconds_used: 3600,
      end_reason: 'completed',
      owner_cents: 1500,
      settlement_status: 'paid',
      payout_status: 'paid',
    },
  ],
};

async function maybeShot(page: Page, name: string) {
  const target = capturePath(name);
  if (!target) return;
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: target, fullPage: true, animations: 'disabled' });
}

test('Streamer puro: menu, isolamento de /owner/*, dashboard S4, filtros, paginação, bancário, suporte e 390px', async ({ page }) => {
  assertNotProduction('card-597-s3s4');
  const calls: string[] = [];
  await installMockApi(
    page,
    makeUserSession(['client'], { is_streamer: true }),
    async ({ route, path: api, url }) => {
      calls.push(`${api}${url.search}`);
      if (api === '/api/streamer/access') {
        await route.fulfill({
          json: {
            linked: true,
            name: 'Maria Souza',
            status: 'active',
            owner_authorized: false,
            is_owner: false,
            has_pix: false,
            pix_masked: null,
            pix_key_type: null,
            terms: TERMS_ACCEPTED,
          },
        });
        return true;
      }
      if (api === '/api/streamer/pix') {
        await route.fulfill({
          json: {
            has_pix: false,
            pix_masked: null,
            pix_key_type: null,
            updated_at: null,
          },
        });
        return true;
      }
      if (api === '/api/streamer/summary') {
        await route.fulfill({ json: SUMMARY_DATA });
        return true;
      }
      if (api === '/api/streamer/sales') {
        const pg = Number(url.searchParams.get('pagina') || '1');
        const sit = url.searchParams.get('situacao');
        if (sit === 'retida') {
          const retidas = SALES_PAGE_1.itens.filter((i) => i.situacao === 'retida');
          await route.fulfill({
            json: {
              itens: retidas,
              pagina: 1,
              limite: 25,
              total: retidas.length,
            },
          });
          return true;
        }
        await route.fulfill({ json: pg === 2 ? SALES_PAGE_2 : SALES_PAGE_1 });
        return true;
      }
      if (api === '/api/streamer/payouts') {
        const pg = Number(url.searchParams.get('pagina') || '1');
        await route.fulfill({
          json: pg === 2
            ? { ...PAYOUTS_SOLO, itens: [PAYOUTS_SOLO.itens[1]], pagina: 2 }
            : PAYOUTS_SOLO,
        });
        return true;
      }
      if (api === '/api/me/stripe-account') {
        await route.fulfill({ json: { enabled: true, status: 'restricted' } });
        return true;
      }
      return false;
    },
  );

  await page.clock.setFixedTime(new Date('2026-12-29T18:00:00Z'));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/streamer');

  // Entrada única na barra lateral: Portal do streamer.
  await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Portal do streamer' })).toBeVisible();
  await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Alugue seu console' })).toHaveCount(0);

  // Menu do portal: sem Cadastro e sem Ajuda; o termo do papel no fim.
  const nav = page.getByRole('navigation', { name: 'Menu do portal do streamer' });
  await expect(nav.getByRole('link')).toHaveText(['Resumo cupons', 'Configurações de recebimento', 'Suporte', 'Termo do Streamer']);

  // Hero, aviso amarelo Stripe, 4 KPIs e gráficos.
  await expect(page.getByText('Meu cupom LIVEMARIA')).toBeVisible();
  await expect(page.getByText('Há valor retido porque sua conta Stripe não está ativa.')).toBeVisible();
  await expect(page.getByText('Disponível para o próximo repasse')).toBeVisible();
  await expect(page.getByText('R$ 31,80').first()).toBeVisible();
  await expect(page.getByText('R$ 24,60', { exact: true })).toBeVisible();
  await expect(page.getByText('R$ 131,40', { exact: true })).toBeVisible();

  // Dívida em aberto (origem Teste) aparece claramente sem misturar nos saldos reais.
  await expect(page.getByText(/Dívida em aberto \(Teste\): R\$\s*4,50/)).toBeVisible();

  // Separação real vs teste (nunca somados): alternar para Teste mostra R$ 9,00, não R$ 40,80.
  const originGroup = page.getByRole('group', { name: 'Origem dos valores' });
  await originGroup.getByRole('button', { name: 'Teste' }).click();
  await expect(page.getByText('R$ 9,00').first()).toBeVisible();
  await expect(page.getByText('R$ 40,80')).toHaveCount(0);
  await originGroup.getByRole('button', { name: 'Real' }).click();

  // Tabelas, alternativa acessível do gráfico (M3), data Pix pura (data_pix), reversão e paginação.
  await page.getByText('Ver em tabela').click();
  await expect(page.locator('details').getByRole('cell', { name: '28/12/2026', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Vendas com cupom' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Meus repasses dos cupons' })).toBeVisible();
  const payoutsSoloRegion = page.getByRole('region', { name: 'Meus repasses dos cupons' });
  await expect(payoutsSoloRegion.getByText('21/12/2026', { exact: true })).toBeVisible();
  await expect(payoutsSoloRegion.getByText('Com reversão')).toBeVisible();
  await expect(payoutsSoloRegion.getByText('R$ 10,00')).toBeVisible();
  const salesRegion = page.getByRole('region', { name: 'Vendas com cupom' });
  await expect(salesRegion.getByText('29/12/2026', { exact: true }).first()).toBeVisible();
  await salesRegion.getByRole('button', { name: 'Próxima' }).click();
  await expect(salesRegion.getByText('Hogwarts Legacy')).toBeVisible();

  // Filtro por situação reseta página e filtra, exibindo todas as retidas coerentes com o resumo (2 reais = R$ 7,50 + 1 teste = R$ 3,00).
  await page.getByLabel('Situação').selectOption('retida');
  await expect(salesRegion.getByText('Comissão em análise.')).toBeVisible();
  await expect(salesRegion.getByText('Aguardando liberação.')).toBeVisible();
  await expect(salesRegion.getByText('R$ 4,50')).toBeVisible();
  expect(calls.some((c) => c.startsWith('/api/streamer/sales') && c.includes('situacao=retida') && c.includes('pagina=1'))).toBe(true);
  // M1: saldos atuais consultam /streamer/summary sem de/ate.
  expect(calls.includes('/api/streamer/summary')).toBe(true);

  await maybeShot(page, 'streamer-cupons-1280.png');

  // Conferir 1024 e 390 sem rolagem lateral e capturar prints nos 3 tamanhos.
  for (const [width, height] of [[1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `streamer-cupons-${width}.png`);
  }
  await page.setViewportSize({ width: 1280, height: 900 });

  // Configurações de recebimento via link do aviso amarelo: cadastro de Pix pelo streamer (S2b).
  await page.getByRole('button', { name: 'Configurações de recebimento' }).click();
  await expect(page.getByRole('heading', { name: 'Configurações de recebimento' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Meus repasses dos cupons' })).toHaveCount(0);
  // Card 617: o streamer puro não vê mais o aviso "Seus repasses ficam no fim do Resumo".
  await expect(page.getByText(/Seus repasses ficam no fim do Resumo/)).toHaveCount(0);
  const pixTrigger = page.getByRole('button', { name: /^Pix para receber comissões de cupons \(streamer\)/ });
  await expect(pixTrigger).toContainText('Não cadastrada');
  await pixTrigger.focus();
  await page.keyboard.press('Enter');
  await expect(pixTrigger).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Ainda não cadastrada')).toBeVisible();
  await expect(page.getByText(/aviso de troca vai por e-mail/i)).toBeVisible();
  for (const [width, height] of [[1280, 900], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `streamer-banco-${width}.png`);
  }
  await page.setViewportSize({ width: 1280, height: 900 });

  // Suporte: sem falar de console nem Ajuda.
  await nav.getByRole('link', { name: 'Suporte' }).click();
  await expect(page.getByText(/dúvidas sobre seu cupom, comissões, repasses ou troca de chave Pix/i)).toBeVisible();
  await expect(page.locator('#suporte')).not.toContainText(/console|Ajuda/i);

  // Streamer puro NUNCA chama endpoints /owner/*.
  expect(calls.filter((c) => c.startsWith('/api/owner/'))).toEqual([]);
});

test('Proprietário puro: Resumo aluguel com Meus repasses do aluguel no fim e Configurações de recebimento sem a grade', async ({ page }) => {
  assertNotProduction('card-597-s3s4');
  await installMockApi(page, makeUserSession(['client', 'owner'], { is_streamer: false }), async ({ route, path: api }) => {
    if (api === '/api/owner/program-terms') {
      await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
      return true;
    }
    if (api === '/api/owner/report') {
      await route.fulfill({ json: OWNER_REPORT });
      return true;
    }
    if (api === '/api/owner/payouts') {
      await route.fulfill({
        json: [
          { id: 'p1', amount_cents: 1500, status: 'paid', destination_masked: '••••09', paid_at: '2026-12-28T13:00:00Z', proof_url: null, owner_share_bps: 6000, game: 'GTA V' },
        ],
      });
      return true;
    }
    if (api === '/api/owner/payout-destination') {
      await route.fulfill({ json: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' } });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: false, status: null } });
      return true;
    }
    return false;
  });

  await page.clock.setFixedTime(new Date('2026-12-29T18:00:00Z'));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario');

  await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Portal do proprietário' })).toBeVisible();
  const nav = page.getByRole('navigation', { name: 'Menu do proprietário' });
  await expect(nav.getByRole('link')).toHaveText(['Resumo aluguel', 'Cadastro', 'Configurações de recebimento', 'Suporte', 'Ajuda', 'Termo do Proprietário']);

  // Meus repasses do aluguel no fim do Resumo aluguel + prints 1280/1024/390.
  await expect(page.getByRole('heading', { name: 'Meus repasses do aluguel' })).toBeVisible();
  for (const [width, height] of [[1280, 900], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `proprietario-resumo-${width}.png`);
  }
  await page.setViewportSize({ width: 1280, height: 900 });

  // Configurações de recebimento sem Meus repasses e com aviso.
  await nav.getByRole('link', { name: 'Configurações de recebimento' }).click();
  await expect(page.getByRole('heading', { name: 'Meus repasses do aluguel' })).toHaveCount(0);
  await expect(page.getByText(/Seus repasses ficam no fim do Resumo, na grade Meus repasses do aluguel/)).toBeVisible();
  await maybeShot(page, 'proprietario-banco-1280.png');
});

test('Proprietário + streamer: Meu portal, UM Resumo com alternador Console/Cupons e abatimento compartilhado', async ({ page }) => {
  assertNotProduction('card-597-s3s4');
  await installMockApi(page, makeUserSession(['client', 'owner'], { is_streamer: true }), async ({ route, path: api }) => {
    if (api === '/api/owner/program-terms') {
      await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
      return true;
    }
    if (api === '/api/streamer/access') {
      await route.fulfill({
        json: {
          linked: true,
          name: 'Maria Dual',
          status: 'active',
          owner_authorized: true,
          is_owner: true,
          has_pix: true,
          pix_masked: '••••45',
          pix_key_type: 'cpf',
          terms: TERMS_ACCEPTED,
        },
      });
      return true;
    }
    if (api === '/api/streamer/pix') {
      await route.fulfill({
        json: {
          has_pix: true,
          pix_masked: '••••45',
          pix_key_type: 'cpf',
          updated_at: null,
        },
      });
      return true;
    }
    if (api === '/api/owner/report') {
      await route.fulfill({ json: OWNER_REPORT });
      return true;
    }
    if (api === '/api/owner/payouts') {
      await route.fulfill({ json: [] });
      return true;
    }
    if (api === '/api/owner/payout-destination') {
      await route.fulfill({ json: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' } });
      return true;
    }
    if (api === '/api/streamer/summary') {
      await route.fulfill({
        json: {
          ...SUMMARY_DATA,
          divida_compartilhada: true,
          aviso_abatimento: 'A dívida é compartilhada com o aluguel e pode ser abatida no próximo lote, conforme o valor disponível.',
        },
      });
      return true;
    }
    if (api === '/api/streamer/sales') {
      await route.fulfill({ json: SALES_PAGE_1 });
      return true;
    }
    if (api === '/api/streamer/payouts') {
      await route.fulfill({ json: PAYOUTS_DUAL });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: true, status: 'active' } });
      return true;
    }
    return false;
  });

  await page.clock.setFixedTime(new Date('2026-12-29T18:00:00Z'));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario');

  await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Meu portal' })).toBeVisible();
  const nav = page.getByRole('navigation', { name: 'Menu do portal' });
  await expect(nav.getByRole('link')).toHaveText(['Resumo', 'Cadastro', 'Configurações de recebimento', 'Suporte', 'Ajuda', 'Termo do Streamer', 'Termo do Proprietário']);

  const switcher = page.getByRole('group', { name: 'O que mostrar no Resumo' });
  await expect(switcher.getByRole('button', { name: 'Console' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('heading', { name: 'Meus repasses do aluguel' })).toBeVisible();

  await switcher.getByRole('button', { name: 'Cupons' }).click();
  await expect(switcher.getByRole('button', { name: 'Cupons' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('heading', { name: 'Resumo de cupons' })).toBeVisible();

  // Dívida compartilhada (perfil duplo) + abatimento compartilhado + reversão + data_pix + prints 1280/1024/390.
  await expect(page.getByText(/Dívida em aberto \(Teste, compartilhada entre aluguel e cupons\): R\$\s*4,50/)).toBeVisible();
  const payoutsSection = page.getByRole('region', { name: 'Meus repasses dos cupons' });
  await expect(payoutsSection.getByText('R$ 30,00')).toBeVisible();
  await expect(payoutsSection.getByText('Bruto de cupons', { exact: true })).toBeVisible();
  await expect(payoutsSection.getByText('Abatido no lote (aluguel e cupons juntos)')).toBeVisible();
  await expect(payoutsSection.getByText(/Líquido da transferência combinada: R\$\s*58,00/)).toBeVisible();
  await expect(payoutsSection.getByText('Com reversão')).toBeVisible();
  await expect(payoutsSection.getByText('R$ 7,00')).toBeVisible();
  await expect(payoutsSection.getByText('21/12/2026', { exact: true })).toBeVisible();
  for (const [width, height] of [[1280, 900], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `dual-cupons-${width}.png`);
  }
  await page.setViewportSize({ width: 1280, height: 900 });

  // Configurações de recebimento no perfil duplo sem grade e com aviso das duas grades.
  await nav.getByRole('link', { name: 'Configurações de recebimento' }).click();
  await expect(page.getByText(/uma grade para o aluguel e outra para os cupons/)).toBeVisible();
  await expect(page.getByRole('heading', { name: /^Meus repasses/ })).toHaveCount(0);
  await maybeShot(page, 'dual-banco-1280.png');

  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await maybeShot(page, 'dual-banco-390.png');
});

test('Estados: vazio, erro com retry, 403 termos não aceitos e bloqueio para equipe', async ({ page }) => {
  assertNotProduction('card-597-s3s4');

  // 1) Vazio + erro com retry.
  let failSummary = true;
  const emptyTotals = {
    disponivel_centavos: 0,
    aguardando_7_dias_centavos: 0,
    aguardando_24_horas_centavos: 0,
    retido_centavos: 0,
    enviado_centavos: 0,
  };
  await installMockApi(page, makeUserSession(['client'], { is_streamer: true }), async ({ route, path: api }) => {
    if (api === '/api/streamer/access') {
      await route.fulfill({ json: { linked: true, name: 'Maria Vazia', owner_authorized: false, is_owner: false, terms: TERMS_ACCEPTED } });
      return true;
    }
    if (api === '/api/streamer/summary') {
      if (failSummary) {
        await route.fulfill({ status: 500, json: { detail: 'Erro temporário' } });
        return true;
      }
      await route.fulfill({
        json: { totais: { real: emptyTotals, teste: emptyTotals, indefinida: emptyTotals }, cupom: null, por_dia: [], por_mes: [], por_jogo: [], por_situacao: [] },
      });
      return true;
    }
    if (api === '/api/streamer/sales') {
      await route.fulfill({ json: { itens: [], pagina: 1, limite: 25, total: 0 } });
      return true;
    }
    if (api === '/api/streamer/payouts') {
      await route.fulfill({ json: { itens: [], pagina: 1, limite: 25, total: 0 } });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: false, status: null } });
      return true;
    }
    return false;
  });

  await page.clock.setFixedTime(new Date('2026-12-29T18:00:00Z'));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/streamer');
  await expect(page.getByText(/Não foi possível carregar o resumo de cupons/)).toBeVisible();
  // B4: chips do herói não exibem R$ 0,00 falso quando o resumo falha.
  await expect(page.locator('.viz-hero-actions .viz-chip')).toHaveCount(0);
  failSummary = false;
  await page.getByRole('button', { name: 'Tentar novamente' }).click();
  await expect(page.getByText('Nenhuma venda com cupom encontrada.')).toBeVisible();
  await expect(page.getByText('Nenhum repasse de cupons ainda.')).toBeVisible();

  // 2) 403 streamer_terms_required em perfil duplo na aba Cupons leva ao aceite.
  await installMockApi(page, makeUserSession(['client', 'owner'], { is_streamer: true }), async ({ route, path: api }) => {
    if (api === '/api/owner/program-terms') {
      await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
      return true;
    }
    if (api === '/api/streamer/access') {
      await route.fulfill({ json: { linked: true, name: 'Maria Sem Termos', owner_authorized: true, is_owner: true, terms: { ...TERMS_ACCEPTED, accepted_at: '2026-12-20T12:00:00Z' } } });
      return true;
    }
    if (api === '/api/streamer/summary' || api === '/api/streamer/sales' || api === '/api/streamer/payouts') {
      await route.fulfill({ status: 403, json: { code: 'streamer_terms_required', detail: 'Aceite os termos atuais.' } });
      return true;
    }
    if (api === '/api/owner/report') {
      await route.fulfill({ json: OWNER_REPORT });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: false, status: null } });
      return true;
    }
    return false;
  });
  await page.goto('/proprietario#cupons');
  await expect(page.getByText(/Os termos atuais da parceria de streamer ainda não foram aceitos/)).toBeVisible();
  await expect(page.getByRole('link', { name: 'Ler e aceitar os termos' })).toHaveAttribute('href', '/streamer');

  // 3) HTTP 429 com Retry-After ao paginar na exportação de PDF mostra aviso claro para aguardar.
  await installMockApi(page, makeUserSession(['client'], { is_streamer: true }), async ({ route, path: api, url }) => {
    if (api === '/api/streamer/access') {
      await route.fulfill({ json: { linked: true, name: 'Maria Limite', status: 'active', owner_authorized: false, is_owner: false, terms: TERMS_ACCEPTED } });
      return true;
    }
    if (api === '/api/streamer/summary') {
      await route.fulfill({ json: SUMMARY_DATA });
      return true;
    }
    if (api === '/api/streamer/sales') {
      const pg = Number(url.searchParams.get('pagina') || '1');
      if (pg > 1) {
        await route.fulfill({
          status: 429,
          headers: { 'Retry-After': '45' },
          json: { code: 'rate_limited', detail: 'Muitas tentativas. Aguarde e tente novamente.' },
        });
        return true;
      }
      await route.fulfill({ json: SALES_PAGE_1 });
      return true;
    }
    if (api === '/api/streamer/payouts') {
      await route.fulfill({ json: { ...PAYOUTS_SOLO, total: 2 } });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: false, status: null } });
      return true;
    }
    return false;
  });
  await page.goto('/streamer');
  await page.getByRole('button', { name: 'Exportar PDF' }).click();
  await expect(page.getByText(/Muitas solicitações ao exportar PDF\. Aguarde 45 segundos e tente novamente\./).first()).toBeVisible();

  // 4) Equipe é bloqueada em /streamer.
  await installMockApi(page, makeUserSession(['admin']));
  await page.goto('/streamer');
  await expect(page.getByText(/Contas da equipe não usam o portal do streamer/)).toBeVisible();
});

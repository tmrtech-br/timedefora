// Card 666: quadros da parceria no portal do streamer (API simulada).
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const CAPTURES_DIR = process.env.CARD666_CAPTURES_DIR || '';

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

const BASE = {
  state: 'active', notices_enabled: true, can_request_exit: false, can_cancel_exit: false, exit_origin: null,
  exit_requested_at: null, exit_preview_date: null, effective_date: null, paused_at: null, pause_until: null,
  portal_notice_at: null, email_sent_at: null, ended_at: null, coupon_code: 'LIVEMARIA', commission_bps: 1000,
  since: '2026-09-02T12:00:00Z', history: [] as Record<string, unknown>[],
};
const event = (name: string, reason: string, role = 'superadmin') =>
  ({ event: name, actor_role: role, reason, effective_date: null, occurred_at: '2027-01-11T17:30:00Z' });
const MOTIVO = 'Estamos reorganizando o programa de parcerias.';
const PAUSA = 'Vamos revisar juntos uma divulgação com preço desatualizado.';

const SCENARIOS: [string, Record<string, unknown>, string | RegExp][] = [
  ['desligado', { ...BASE, notices_enabled: false, state: 'paused' }, 'Disponível para o próximo repasse'],
  ['ativa', { ...BASE, can_request_exit: true, exit_preview_date: '2027-01-20' }, 'Sua parceria'],
  ['aviso-pendente', { ...BASE, state: 'exit_requested', exit_origin: 'platform', portal_notice_at: '2027-01-11T17:30:00Z',
    history: [event('termination_requested', MOTIVO)] }, 'Data ainda não vale'],
  ['data-definida', { ...BASE, state: 'exit_scheduled', exit_origin: 'platform', effective_date: '2027-01-22',
    portal_notice_at: '2027-01-11T17:30:00Z', email_sent_at: '2027-01-13T17:30:00Z',
    history: [event('termination_requested', MOTIVO)] }, 'Sua parceria será encerrada em 22/01/2027'],
  ['pausada', { ...BASE, state: 'paused', can_request_exit: true, exit_preview_date: '2027-01-20',
    paused_at: '2027-01-11T17:30:00Z', pause_until: '2027-02-10T17:30:00Z', history: [event('paused', PAUSA)] },
  'Sua parceria está pausada'],
  ['saida', { ...BASE, state: 'exit_scheduled', exit_origin: 'streamer', can_cancel_exit: true,
    exit_requested_at: '2027-01-11T17:30:00Z', effective_date: '2027-01-20' }, 'Saída agendada'],
  ['encerrada-na-hora', { ...BASE, state: 'ended', ended_at: '2027-01-11T17:30:00Z',
    history: [event('ended', 'Cupom anunciado em site de cupons, com promessa de desconto que não existe.')] },
  'Encerrada imediatamente'],
];

// Termo pendente fecha o portal, mas o prazo corre: o aviso tem de continuar visível.
for (const status of ['active', 'archived']) {
  test(`parceria com termo pendente (${status}): o aviso continua na tela`, async ({ page }) => {
    assertNotProduction('card-666');
    const partnership = { ...BASE, state: 'exit_scheduled', exit_origin: 'platform', effective_date: '2027-01-20',
      portal_notice_at: '2027-01-11T17:30:00Z', email_sent_at: '2027-01-11T17:30:00Z',
      history: [event('termination_requested', MOTIVO)] };
    await installMockApi(page, makeUserSession(['client'], { is_streamer: true }), async ({ route, path: api }) => {
      const json = api === '/api/streamer/access' ? { linked: true, name: 'Maria Souza', status,
        owner_authorized: false, is_owner: false, has_pix: true, pix_masked: '***', pix_key_type: 'cpf',
        terms: { ...TERMS_ACCEPTED, accepted_at: null } }
        : api === '/api/streamer/partnership' ? partnership : null;
      if (!json) return false;
      await route.fulfill({ json });
      return true;
    });
    await page.clock.setFixedTime(new Date('2027-01-11T18:00:00Z'));
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await page.goto('/streamer');
      await expect(page.getByText('Sua parceria será encerrada em 20/01/2027')).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (CAPTURES_DIR) {
        await page.screenshot({ path: path.join(CAPTURES_DIR, `termo-pendente-${status}-${width}.png`), fullPage: true, animations: 'disabled' });
      }
    }
  });
}

test('saída agendada com o cupom pausado não promete que ele vale até a data', async ({ page }) => {
  assertNotProduction('card-666');
  const partnership = { ...BASE, state: 'exit_scheduled', exit_origin: 'streamer', can_cancel_exit: true,
    coupon_paused: true, paused_at: '2027-01-11T17:30:00Z', pause_until: '2027-02-10T17:30:00Z',
    exit_requested_at: '2027-01-11T17:30:00Z', effective_date: '2027-01-20', history: [event('paused', PAUSA)] };
  await installMockApi(page, makeUserSession(['client'], { is_streamer: true }), async ({ route, path: api }) => {
    const json = api === '/api/streamer/access' ? { linked: true, name: 'Maria Souza', status: 'paused',
      owner_authorized: false, is_owner: false, has_pix: true, pix_masked: '***', pix_key_type: 'cpf', terms: TERMS_ACCEPTED }
      : api === '/api/streamer/summary' ? SUMMARY_DATA
      : api === '/api/streamer/partnership' ? partnership
      : api === '/api/streamer/sales' || api === '/api/streamer/payouts' ? { itens: [], pagina: 1, limite: 25, total: 0 }
      : null;
    if (!json) return false;
    await route.fulfill({ json });
    return true;
  });
  await page.clock.setFixedTime(new Date('2027-01-11T18:00:00Z'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/streamer');
  await expect(page.getByText('O cupom LIVEMARIA segue pausado.', { exact: false })).toBeVisible();
  await expect(page.getByText('vale até 20/01/2027', { exact: false })).toHaveCount(0);
  if (CAPTURES_DIR) {
    await page.screenshot({ path: path.join(CAPTURES_DIR, 'saida-pausada-390.png'), fullPage: true, animations: 'disabled' });
  }
});

for (const [name, partnership, expected] of SCENARIOS) {
  test(`parceria ${name}: 390 e 1440 sem rolagem lateral`, async ({ page }) => {
    assertNotProduction('card-666');
    await installMockApi(page, makeUserSession(['client'], { is_streamer: true }), async ({ route, path: api }) => {
      const json = api === '/api/streamer/access' ? { linked: true, name: 'Maria Souza', status: 'active',
        owner_authorized: false, is_owner: false, has_pix: true, pix_masked: '***', pix_key_type: 'cpf', terms: TERMS_ACCEPTED }
        : api === '/api/streamer/summary' ? SUMMARY_DATA
        : api === '/api/streamer/partnership' ? partnership
        : api === '/api/streamer/sales' || api === '/api/streamer/payouts' ? { itens: [], pagina: 1, limite: 25, total: 0 }
        : null;
      if (!json) return false;
      await route.fulfill({ json });
      return true;
    });
    await page.clock.setFixedTime(new Date('2027-01-11T18:00:00Z'));
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await page.goto('/streamer');
      await expect(page.getByText(expected).first()).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (name === 'desligado') await expect(page.getByText('Sua parceria', { exact: false })).toHaveCount(0);
      if (CAPTURES_DIR) {
        await page.screenshot({ path: path.join(CAPTURES_DIR, `${name}-${width}.png`), fullPage: true, animations: 'disabled' });
      }
    }
    if (name === 'ativa') {
      await page.getByRole('button', { name: 'Pedir saída' }).click();
      await expect(page.getByRole('dialog', { name: 'Pedir saída da parceria?' })).toBeVisible();
      if (CAPTURES_DIR) await page.screenshot({ path: path.join(CAPTURES_DIR, 'pedir-saida-390.png'), animations: 'disabled' });
    }
  });
}

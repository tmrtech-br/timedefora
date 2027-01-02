import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

const CAPTURES_DIR = process.env.CARD688_CAPTURES_DIR || '';

const OWNER_BODY = [
  'Este termo regula a disponibilização do seu console no programa de aluguel da plataforma Time de Fora. O aceite é registrado com a sua conta, a versão deste texto, data, hora e IP.',
  '',
  '## 1. Objeto e disponibilidade do console',
  'O proprietário disponibiliza o console cadastrado nos horários ofertados na agenda do portal, mantendo o aparelho conectado à energia e à internet cabeada com estabilidade.',
  'Durante o preparo e o horário de uma sessão reservada, o console deve permanecer livre para uso exclusivo do jogador que contratou a sessão.',
  '',
  '## 2. Conta PSN e riscos de suspensão',
  'A vinculação da conta PSN é de responsabilidade do proprietário e serve exclusivamente para o controle das sessões no programa de aluguel.',
  'O uso de contas em compartilhamento remoto envolve risco de restrição ou suspensão pela fabricante; o proprietário declara ciência expressa desse risco antes de ativar o console.',
  '',
  '## 3. Comissão e repasse ao proprietário',
  'A comissão da Plataforma é calculada sobre o preço da sessão, antes de cupom de desconto de parceiro. O proprietário recebe sua parcela sobre sessões realizadas sem incidente.',
  'Para vendas realizadas após o aceite deste termo, o repasse é liberado conforme o prazo vigente e enviado no repasse semanal pelo intermediador ativo ou por Pix à chave cadastrada no portal.',
  '',
  '## 4. Cadastro de recebimento e crédito retido',
  'Sem chave Pix válida ou cadastro de recebimento completo quando exigido, o valor fica retido como crédito reclamável do proprietário, sem perda nem apropriação pela Plataforma.',
  '',
  '## 5. Dados pessoais (LGPD) e encerramento',
  'Usamos seus dados cadastrais, chave Pix cifrada e registros de aceite para operar o programa, realizar pagamentos e cumprir obrigações legais. Qualquer das partes pode encerrar a participação respeitando sessões já confirmadas.',
].join('\n');

const STREAMER_BODY = [
  "Este termo regula a parceria de divulgação por cupom entre você ('Streamer') e a plataforma Time de Fora. O aceite é registrado com a sua conta, a versão deste texto, data, hora e IP. A parceria é exclusiva para pessoas com 18 anos ou mais.",
  '',
  '## 1. Quando a comissão é devida',
  '1.1. A comissão é calculada sobre o preço cheio da venda feita com o seu cupom, antes do desconto, no percentual do seu cadastro no momento da compra. Mudanças posteriores de percentual não alcançam vendas já feitas.',
  '1.2. A comissão é devida sobre sessão realizada sem pendência. Reembolso parcial reduz a comissão na mesma proporção do valor devolvido.',
  '',
  '## 2. Não comparecimento do jogador (no-show)',
  '2.1. Há não comparecimento quando a sessão é encerrada sem o jogador ter se conectado e sem falha do console ou da Plataforma. Se a Plataforma retiver o valor integral da venda, você recebe 50% da comissão.',
  '',
  '## 3. Retenção para análise — com prazo',
  '3.1. Enquanto houver incidente aberto ou sem responsabilidade definida, cancelamento ou estorno em andamento ou sessão encerrada fora do normal, o valor pode ficar retido para análise da equipe em até 10 dias úteis.',
  '',
  '## 4. Prazo e forma de repasse',
  '4.1. O repasse é semanal, pelo intermediador ativo em operação real para a sua conta ou por Pix à chave cadastrada. Percentual, prazo e meio vigentes no momento da venda valem para aquela venda.',
  '',
  '## 5. Dados pessoais (LGPD) e encerramento',
  '5.1. Usamos seu nome, e-mail, canais informados, chave Pix cifrada, cupons, vendas, comissões e registros de aceite para operar a parceria e pagar repasses. A parceria pode ser encerrada por qualquer das partes.',
].join('\n');

async function mockTermsApis(page: Page, { isOwner = true } = {}) {
  await page.route('**/api/**', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (pathname === '/api/me/session') {
      return reply({
        authenticated: true,
        user: {
          id: 'u-688',
          username: 'usuario_qa',
          full_name: 'Usuário QA',
          email: 'qa@timedefora.local',
          roles: isOwner ? ['client', 'owner'] : ['client'],
          email_verified: true,
          has_password: true,
          adult_confirmed: true,
          is_streamer: true,
          unread_notifications: 0,
          terms_pending: false,
          active_session: false,
        },
      });
    }
    if (pathname === '/api/maintenance') return reply({ state: 'off' });
    if (pathname === '/api/features') return reply({ psapp_link_enabled: true });
    if (pathname === '/api/owner/program-terms') {
      return reply({
        id: 'owner-25',
        version: '2.5',
        title: 'Termos do Proprietário',
        body: OWNER_BODY,
        published_at: '2026-12-20T12:00:00Z',
        sections: [
          '1. Objeto e disponibilidade do console',
          '2. Conta PSN e riscos de suspensão',
          '3. Comissão e repasse ao proprietário',
          '4. Cadastro de recebimento e crédito retido',
          '5. Dados pessoais (LGPD) e encerramento',
        ],
        text_hash: 'a'.repeat(64),
        accepted_at: null,
        is_owner: isOwner,
        is_staff: false,
        previously_accepted: isOwner,
        notice: null,
      });
    }
    if (pathname === '/api/streamer/access') {
      return reply({
        linked: true,
        name: 'Streamer QA',
        status: 'active',
        owner_authorized: false,
        is_owner: isOwner,
        has_pix: true,
        pix_masked: '••••44',
        pix_key_type: 'cpf',
        terms: {
          id: 'streamer-16',
          version: '1.6',
          title: 'Termos do Streamer',
          body: STREAMER_BODY,
          text_hash: 'b'.repeat(64),
          accepted_at: null,
        },
      });
    }
    return reply([]);
  });
}

async function inspectTermsLayout(page: Page, routePath: string, width: number, height: number, captureName?: string) {
  await page.setViewportSize({ width, height });
  await page.goto(routePath, { waitUntil: 'networkidle' });
  const form = page.locator('form.enroll');
  await expect(form).toBeVisible();
  for (const selector of ['.terms-shell', '.enroll-hero', '.enroll-bar', '.enroll-intro', '.enroll-list', '.enroll-confirm']) {
    await expect(page.locator(selector).first()).toBeVisible();
  }

  const metrics = await page.evaluate(() => {
    const content = document.querySelector('.content') || document.querySelector('main')!;
    const shell = document.querySelector('.terms-shell')!;
    const formEl = document.querySelector('form.enroll')!;
    const cRect = content.getBoundingClientRect();
    const sRect = shell.getBoundingClientRect();
    const fRect = formEl.getBoundingClientRect();
    return {
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      contentWidth: Math.round(cRect.width),
      shellWidth: Math.round(sRect.width),
      formWidth: Math.round(fRect.width),
      shellCenterDelta: Math.abs((sRect.left - cRect.left) - (cRect.right - sRect.right)),
      formCenterDelta: Math.abs((fRect.left - cRect.left) - (cRect.right - fRect.right)),
    };
  });

  expect(metrics.overflow).toBe(false);
  if (CAPTURES_DIR && captureName) {
    fs.mkdirSync(CAPTURES_DIR, { recursive: true });
    await page.screenshot({ path: path.join(CAPTURES_DIR, captureName), fullPage: true, animations: 'disabled' });
  }
  return metrics;
}

test('termos de proprietário e streamer têm o mesmo layout centralizado, mais largo e sem overflow (1440 e 390)', async ({ page }) => {
  assertNotProduction('card-688-termos-layout');
  await mockTermsApis(page, { isOwner: true });

  const ownerDesktop = await inspectTermsLayout(page, '/proprietario/termos', 1440, 900, 'proprietario-termos-depois-1440.png');
  const streamerDesktop = await inspectTermsLayout(page, '/streamer#aceitar', 1440, 900, 'streamer-termos-depois-1440.png');

  expect(ownerDesktop.formWidth).toBeGreaterThanOrEqual(880);
  expect(ownerDesktop.formWidth).toBeLessThanOrEqual(960);
  expect(Math.abs(ownerDesktop.formWidth - streamerDesktop.formWidth)).toBeLessThanOrEqual(1);
  expect(Math.abs(ownerDesktop.shellWidth - streamerDesktop.shellWidth)).toBeLessThanOrEqual(1);
  expect(ownerDesktop.shellCenterDelta).toBeLessThanOrEqual(2);
  expect(ownerDesktop.formCenterDelta).toBeLessThanOrEqual(2);
  expect(streamerDesktop.shellCenterDelta).toBeLessThanOrEqual(2);
  expect(streamerDesktop.formCenterDelta).toBeLessThanOrEqual(2);

  const ownerMobile = await inspectTermsLayout(page, '/proprietario/termos', 390, 844, 'proprietario-termos-depois-390.png');
  const streamerMobile = await inspectTermsLayout(page, '/streamer#aceitar', 390, 844, 'streamer-termos-depois-390.png');

  expect(Math.abs(ownerMobile.formWidth - streamerMobile.formWidth)).toBeLessThanOrEqual(1);
  expect(ownerMobile.formCenterDelta).toBeLessThanOrEqual(2);
  expect(streamerMobile.formCenterDelta).toBeLessThanOrEqual(2);
});

test('adesão inicial do proprietário em /proprietario usa o mesmo contêiner centralizado', async ({ page }) => {
  assertNotProduction('card-688-termos-layout');
  await mockTermsApis(page, { isOwner: false });

  const enrollDesktop = await inspectTermsLayout(page, '/proprietario', 1440, 900);
  expect(enrollDesktop.formWidth).toBeGreaterThanOrEqual(880);
  expect(enrollDesktop.formCenterDelta).toBeLessThanOrEqual(2);
});

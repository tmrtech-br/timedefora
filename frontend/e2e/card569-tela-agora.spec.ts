import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 569: tela "Agora" (só leitura). Toda a API é simulada.
test.beforeEach(() => assertNotProduction('card569-tela-agora'));

const NOW = '2026-12-28T21:57:00Z';
const base = {
  platform: 'PS5', status: 'online', agent_name: 'PC Sala A', owner_name: 'Time de Fora',
  last_signal_at: NOW, next_reservation_at: null, note: null, session: null, preparation: null, failure: null,
};
const failure = {
  code: 'limpeza_pendente',
  what: 'O console não pôde ser preparado porque a operação anterior não foi encerrada com confirmação.',
  stage: 'Antes de abrir o jogo: encerramento da operação anterior',
  reason: 'O computador do agente ainda não confirmou que limpou o console.',
  steps: [
    'Veja em "Agentes e dispositivos" se o computador do agente deste console está online.',
    'Se estiver offline, ligue o computador, confira a internet e abra o programa do agente.',
    'Aguarde cerca de 2 minutos e veja nesta tela se o recibo de limpeza passou a "confirmada".',
    'Se a reserva afetada ainda estiver pendente, remarque ou cancele em "Reservas".',
    'Se o recibo continuar sem confirmação, chame o suporte técnico com o código do console.',
  ],
  at: '2026-12-28T21:57:00Z',
  open: true,
  attempts: 3,
  receipts: [{ attempt: 3, status: 'aguardando', at: '2026-12-28T21:45:00Z' }],
  tried: ['3 tentativa(s) automática(s) de preparo.', 'Incidente aberto e equipe avisada.'],
  reservation_code: 'TDF-DEMO1',
  game: 'Ilha dos Autômatos',
};
const consoles = [
  {
    ...base, id: 'c1', code: 'DEMO-01', name: 'Console Azul', state: 'sessao',
    session: { client: 'ma••••a', game: 'Corrida das Dunas', reservation_code: 'TDF-DEMO0', ends_at: '2026-12-28T22:27:00Z' },
  },
  { ...base, id: 'c2', code: 'DEMO-02', name: 'Console Laranja', state: 'manutencao', status: 'maintenance', failure },
  {
    ...base, id: 'c3', code: 'DEMO-03', name: 'Console Verde', state: 'limpeza',
    agent_name: 'PC Sala B', owner_name: 'dono_ps5', failure,
    note: 'Aguardando a confirmação de limpeza da operação anterior; novos preparos ficam parados.',
  },
  { ...base, id: 'c4', code: 'DEMO-04', name: 'Console Cinza', state: 'desativado', status: 'disabled', agent_name: null },
];

const VIEWPORTS = [
  { name: '1440', width: 1440, height: 900 },
  { name: '820', width: 820, height: 1180 },
  { name: '844x390', width: 844, height: 390 },
  { name: '390', width: 390, height: 844 },
] as const;

async function open(page: Page) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path !== '/api/admin/console-now') return false;
    await route.fulfill({ json: { now: NOW, sessions_visible: true, consoles } });
    return true;
  });
  await page.goto('/admin/agora');
  await expect(page.getByRole('heading', { name: 'Agora', exact: true })).toBeVisible();
}

const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const card = (page: Page, name: string) => page.getByRole('article', { name });

for (const vp of VIEWPORTS) {
  test(`tela Agora em ${vp.name} (${vp.width}x${vp.height})`, async ({ page }) => {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await open(page);

    const azul = card(page, 'Console Azul');
    const laranja = card(page, 'Console Laranja');
    const verde = card(page, 'Console Verde');
    const cinza = card(page, 'Console Cinza');

    // 1) Grade uniforme: todos os cartões com mesma largura e mesma altura nos 4 viewports,
    //    e a área rolável ocupa toda a altura restante do cartão (sem faixa vazia abaixo).
    const cardLocators = [azul, laranja, verde, cinza];
    const boxes = await Promise.all(cardLocators.map((c) => c.boundingBox()));
    const scrollBoxes = await Promise.all(cardLocators.map((c) => c.getByTestId('card-scroll').boundingBox()));
    for (const box of boxes) expect(box).not.toBeNull();
    for (const box of scrollBoxes) expect(box).not.toBeNull();
    const [first, ...rest] = boxes as NonNullable<(typeof boxes)[number]>[];
    for (const box of rest) {
      expect(Math.abs(box.width - first.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(box.height - first.height)).toBeLessThanOrEqual(1);
    }
    const [firstScroll, ...restScroll] = scrollBoxes as NonNullable<(typeof scrollBoxes)[number]>[];
    for (let i = 0; i < cardLocators.length; i += 1) {
      const cardBox = boxes[i]!;
      const bodyBox = scrollBoxes[i]!;
      const bottomGap = (cardBox.y + cardBox.height) - (bodyBox.y + bodyBox.height);
      expect(bottomGap).toBeGreaterThanOrEqual(0);
      expect(bottomGap).toBeLessThanOrEqual(16);
    }
    for (const bodyBox of restScroll) {
      expect(Math.abs(bodyBox.height - firstScroll.height)).toBeLessThanOrEqual(2);
    }

    // Rolagem interna quando o conteúdo excede a altura do cartão, sem expandir o cartão.
    const laranjaScroll = laranja.getByRole('region', { name: 'Detalhes de Console Laranja' });
    await expect(laranjaScroll).toHaveAttribute('tabindex', '0');
    await laranjaScroll.focus();
    await expect(laranjaScroll).toBeFocused();
    await page.keyboard.press('PageDown');
    await expect.poll(() => laranjaScroll.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    await laranjaScroll.evaluate((el) => { el.scrollTo({ top: 0, behavior: 'instant' }); });

    const scrollInfo = await laranja.getByTestId('card-scroll').evaluate((el) => {
      const style = getComputedStyle(el);
      el.scrollTo({ top: 0, behavior: 'instant' });
      const before = el.scrollTop;
      el.scrollTop = 120;
      const after = el.scrollTop;
      el.scrollTop = 0;
      return {
        overflowY: style.overflowY,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
        before,
        after,
      };
    });
    expect(['auto', 'scroll']).toContain(scrollInfo.overflowY);
    expect(scrollInfo.scrollHeight).toBeGreaterThan(scrollInfo.clientHeight);
    expect(scrollInfo.scrollWidth).toBeLessThanOrEqual(scrollInfo.clientWidth);
    expect(scrollInfo.after).toBeGreaterThan(scrollInfo.before);

    // 2) Ordem dos campos da falha + linha divisória entre eles.
    const failureHeading = laranja.getByRole('heading', { name: /^Última falha - .+ - em aberto$/ });
    await expect(failureHeading).toBeVisible();
    const layoutOrder = await laranja.evaluate((article) => {
      const head = article.querySelector('h3');
      const dts = Array.from(article.querySelectorAll('section dl dt'));
      const etapa = dts.find((el) => el.textContent === 'Etapa')?.parentElement;
      const motivo = dts.find((el) => el.textContent === 'Motivo')?.parentElement;
      const codigo = dts.find((el) => el.textContent === 'Código')?.parentElement;
      const resolve = Array.from(article.querySelectorAll('h4')).find((el) => el.textContent === 'Como resolver')?.parentElement;
      const olItems = resolve?.querySelectorAll('ol li').length ?? 0;
      const rows = [etapa, motivo, codigo, resolve];
      return {
        ys: [head, ...rows].map((el) => el?.getBoundingClientRect().top ?? -1),
        borders: rows.map((el) => el ? { w: getComputedStyle(el).borderTopWidth, s: getComputedStyle(el).borderTopStyle } : null),
        olItems,
      };
    });
    for (let i = 1; i < layoutOrder.ys.length; i += 1) {
      expect(layoutOrder.ys[i]).toBeGreaterThan(layoutOrder.ys[i - 1]);
    }
    for (const border of layoutOrder.borders) {
      expect(border).not.toBeNull();
      expect(border!.w).not.toBe('0px');
      expect(border!.s).toBe('solid');
    }
    expect(layoutOrder.olItems).toBe(5);

    // 3) Agente e Proprietário em cada cartão + preserva máscara do cliente e informações.
    await expect(azul).toContainText('Agente');
    await expect(azul).toContainText('PC Sala A');
    await expect(azul).toContainText('Proprietário');
    await expect(azul).toContainText('Time de Fora');
    await expect(azul).toContainText('ma••••a');
    await expect(azul).toContainText(/restam (30:00|29:5\d)/);

    await expect(verde).toContainText('Aguardando limpeza');
    await expect(verde).toContainText('PC Sala B');
    await expect(verde).toContainText('dono_ps5');

    await expect(cinza).toContainText('Desativado');
    await expect(cinza).toContainText('Sem agente');
    await expect(cinza).toContainText('Time de Fora');

    for (const text of ['Falha em aberto', 'Como resolver', 'TDF-DEMO1', 'ainda não confirmada pelo agente', 'O que o sistema já tentou', 'em aberto']) {
      await expect(laranja).toContainText(text);
    }
    const openAlert = laranja.getByText(/Falha em aberto/);
    await expect(openAlert).toBeVisible();
    expect(await openAlert.evaluate((el) => getComputedStyle(el).whiteSpace)).toBe('nowrap');
    await expect(azul).not.toContainText('Falha em aberto');

    expect(await noSideScroll(page)).toBeLessThanOrEqual(0);
    // Só consulta: sem botões de ação.
    await expect(page.getByRole('button', { name: /Encerrar|Manutenção \/|Liberar|Ver log/ })).toHaveCount(0);

    if (process.env.SHOT_DIR) {
      await page.screenshot({ path: `${process.env.SHOT_DIR}/card-569-${vp.name}.png`, fullPage: true });
    }

    // Filtro "Falha em aberto (2)" mostra somente os 2 consoles com falha aberta.
    const openFailureFilter = page.getByRole('button', { name: 'Falha em aberto (2)' });
    await expect(openFailureFilter).toBeVisible();
    await openFailureFilter.click();
    await expect(openFailureFilter).toHaveAttribute('aria-pressed', 'true');
    await expect(laranja).toBeVisible();
    await expect(verde).toBeVisible();
    await expect(azul).toHaveCount(0);
    await expect(cinza).toHaveCount(0);

    await page.getByRole('button', { name: 'Em sessão (1)' }).click();
    await expect(laranja).toHaveCount(0);
    await expect(azul).toBeVisible();
  });
}

test('tela Agora: falha em aberto no topo com sessao, falha resolvida e estado vazio', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const resolvedFailure = { ...failure, open: false };
  const mixedConsoles = [
    {
      ...base, id: 'm1', code: 'DEMO-10', name: 'Console Sessao Com Falha', state: 'sessao',
      session: { client: 'jo••••a', game: 'Corrida das Dunas', reservation_code: 'TDF-DEMO9', ends_at: '2026-12-28T22:27:00Z' },
      failure,
    },
    { ...base, id: 'm2', code: 'DEMO-11', name: 'Console Resolvido', state: 'livre', failure: resolvedFailure },
  ];
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path !== '/api/admin/console-now') return false;
    await route.fulfill({ json: { now: NOW, sessions_visible: true, consoles: mixedConsoles } });
    return true;
  });
  await page.goto('/admin/agora');
  await expect(page.getByRole('heading', { name: 'Agora', exact: true })).toBeVisible();

  const comFalha = card(page, 'Console Sessao Com Falha');
  await expect(comFalha).toContainText('Falha em aberto');
  await expect(comFalha).toContainText('Sessão atual');

  const resolvido = card(page, 'Console Resolvido');
  await expect(resolvido).not.toContainText('Falha em aberto');
  await expect(resolvido.locator('details summary')).toHaveText('Como resolver, se voltar a acontecer');

  // Filtro "Falha em aberto (1)" exclui falha resolvida (open: false).
  await page.getByRole('button', { name: 'Falha em aberto (1)' }).click();
  await expect(comFalha).toBeVisible();
  await expect(resolvido).toHaveCount(0);

  await page.getByRole('button', { name: 'Offline (0)' }).click();
  await expect(page.getByText('Nenhum console neste estado agora.')).toBeVisible();
});

test('tela Agora: sessions_visible=false oculta detalhes da sessao', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path !== '/api/admin/console-now') return false;
    await route.fulfill({
      json: {
        now: NOW,
        sessions_visible: false,
        consoles: [{ ...base, id: 'm3', code: 'DEMO-12', name: 'Console Sem Visao Sessao', state: 'sessao' }],
      },
    });
    return true;
  });
  await page.goto('/admin/agora');
  await expect(page.getByRole('heading', { name: 'Agora', exact: true })).toBeVisible();
  await expect(card(page, 'Console Sem Visao Sessao')).toContainText('Detalhes da sessão exigem acesso');
  await page.getByRole('button', { name: 'Falha em aberto (0)' }).click();
  await expect(page.getByText('Nenhum console com falha em aberto agora.')).toBeVisible();
});

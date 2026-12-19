import { expect, test, type Page } from '@playwright/test';
import { assertCleanGeometry } from '../helpers/layout';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';

const LONG = 'Falha de preparação do PS5-01 com descrição propositalmente longa para validar a quebra de linha da análise em telas pequenas sem cortar nenhuma palavra importante do incidente';
const SAVED = [
  'LINHA DO TEMPO',
  '12:00 reserva confirmada',
  '12:05 preparo falhou na tentativa 2',
  '',
  'CAUSA PROVÁVEL (certeza média)',
  'Console em tela de seleção de perfil depois do wake, mensagem longa sem espaços: ' + 'x'.repeat(120),
  '',
  'EVIDÊNCIAS',
  '- Preparo com status failed',
  '- Agente online no último heartbeat',
  '',
  'PRÓXIMOS PASSOS',
  '1. Verificar o perfil padrão no console',
  '2. Executar o diagnóstico do ConsoleAgent',
].join('\n');
const FRESH = 'LINHA DO TEMPO\nNova leitura às 12:30.\n\nCAUSA PROVÁVEL (certeza alta)\nHDMI sem sinal.';
const PLAIN_SAVED = 'HDMI: sem sinal no segundo console.\nConferir alimentação e cabo antes de reabrir.';

const ACTIVE_SESSION = {
  id: 'ses-1',
  reservation_id: 'res-1',
  code: 'RES-0252',
  username: 'jogador_qa',
  title: 'Astro Bot',
  console_name: 'PS5-01',
  contract_ends_at: '2026-12-09T14:00:00Z',
  input_device: 'gamepad',
  adapter_method: 'chiaki',
};
const INCIDENT = { id: 'inc-1', kind: 'console_failure', console_name: 'PS5-01', description: LONG, started_at: '2026-12-09T12:00:00Z', resolved_at: null, compensation: 'none' };
const RESOLVED = { ...INCIDENT, id: 'inc-2', console_name: 'PS5-02', resolved_at: '2026-12-09T13:00:00Z', compensation_notes: 'Sem compensação registrada após conferência completa da sessão' };

type Opts = { aiOn?: boolean; saved?: boolean; failPost?: boolean; failInitialGetOnce?: boolean; delayGetMs?: number; delayPostMs?: number };

async function setup(page: Page, { aiOn = true, saved = true, failPost = false, failInitialGetOnce = false, delayGetMs = 0, delayPostMs = 0 }: Opts = {}) {
  assertNotProduction('mel0252-layout-analise-ia');
  let failLoads = failInitialGetOnce;
  await installMockApi(page, makeUserSession(['admin', 'superadmin']), async ({ route, path, method, url }) => {
    if (path === '/api/admin/sessions') { route.fulfill({ json: [ACTIVE_SESSION] }); return true; }
    if (path === '/api/admin/incidents/ai-status') { route.fulfill({ json: { enabled: aiOn } }); return true; }
    if (path === '/api/admin/incidents') {
      route.fulfill({ json: url.searchParams.get('open_only') === 'false' ? [INCIDENT, RESOLVED] : [INCIDENT] });
      return true;
    }
    if (/^\/api\/admin\/incidents\/inc-[12]\/ai-analysis$/.test(path)) {
      const isResolved = path.includes('/inc-2/');
      if (method === 'POST') {
        if (delayPostMs > 0) await new Promise((resolve) => setTimeout(resolve, delayPostMs));
        if (failPost) route.fulfill({ status: 503, json: { code: 'ai_unavailable', message: 'A IA não respondeu agora.' } });
        else route.fulfill({ json: { content: FRESH, created_at: '2026-12-12T15:30:00Z' } });
      } else {
        if (delayGetMs > 0) await new Promise((resolve) => setTimeout(resolve, delayGetMs));
        if (failLoads) {
          route.fulfill({ status: 502, json: { code: 'upstream_error', message: 'Falha ao carregar análise salva.' } });
          return true;
        }
        const content = isResolved ? PLAIN_SAVED : SAVED;
        route.fulfill({ json: { analysis: saved ? { content, created_at: '2026-12-12T15:00:00Z' } : null } });
      }
      return true;
    }
    return false;
  });
  return { allowLoad: () => { failLoads = false; } };
}

async function openSessions(page: Page) {
  await page.goto('/admin/sessoes', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
}

/** Nenhum botão visível pode cortar texto: o conteúdo cabe na caixa do botão nas duas direções. */
async function expectNoClippedButtons(page: Page, label: string) {
  const clipped = await page.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>('button.btn')).filter((b) => {
    const style = window.getComputedStyle(b);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const r = b.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && (b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1);
  }).map((b) => `${(b.textContent || '').trim().slice(0, 40)} ${b.scrollWidth}x${b.scrollHeight}>${b.clientWidth}x${b.clientHeight}`));
  expect(clipped, `Botões com texto cortado em ${label}`).toEqual([]);
}

const VIEWPORTS = [
  { name: 'celular 390x844', width: 390, height: 844 },
  { name: 'celular 360x640', width: 360, height: 640 },
  { name: 'tablet 820x1180', width: 820, height: 1180 },
  { name: 'desktop 1366x768', width: 1366, height: 768 },
];

test.describe('[MEL-0252] Analisar com IA: botão e layout da análise @admin @responsividade', () => {
  test.skip(isProductionTarget(), 'Mock de painel admin/IA executa apenas fora de produção.');

  for (const vp of VIEWPORTS) {
    test(`[MEL-0252][CT-01] Botão com texto integral e análise em blocos em ${vp.name}`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await setup(page);
      await openSessions(page);

      const buttons = page.getByRole('button', { name: /^Ações do incidente / });
      await expect(buttons.first()).toBeVisible();
      expect(await buttons.count(), 'um botão por incidente (aberto e resolvido)').toBe(2);
      const visibleInCards = await buttons.evaluateAll((els) => els.map((btn) => {
        const card = btn.closest('.card');
        if (!card) return false;
        const br = btn.getBoundingClientRect();
        const cr = card.getBoundingClientRect();
        return br.left >= cr.left - 1 && br.right <= cr.right + 1;
      }));
      expect(visibleInCards, `Botões visíveis sem corte lateral no card em ${vp.name}`).toEqual([true, true]);
      await expectNoClippedButtons(page, `${vp.name} lista`);
      await assertCleanGeometry(page, `${vp.name} lista`);

      await buttons.last().click();
      await expect(page.getByRole('menuitem', { name: 'Analisar com a IA' })).toBeVisible();
      await page.keyboard.press('Escape');

      // Incidente aberto: blocos estruturados em seções legíveis, alinhadas e sem overflow
      await buttons.first().click();
      await page.getByRole('menuitem', { name: 'Analisar com a IA' }).click();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText(LONG)).toBeVisible();
      await expect(dialog.getByText(/Sugestão gerada em/)).toHaveAttribute('data-state', 'saved');
      await expect(dialog.getByRole('heading', { level: 3 })).toHaveText(['LINHA DO TEMPO', 'CAUSA PROVÁVEL (certeza média)', 'EVIDÊNCIAS', 'PRÓXIMOS PASSOS']);
      await expect(dialog.getByRole('listitem')).toHaveCount(4);
      await expect(dialog.getByText('Preparo com status failed')).toBeVisible();

      const layoutMetrics = await dialog.evaluate((el) => {
        const sections = Array.from(el.querySelectorAll<HTMLElement>('.ai-analysis-section'));
        const rects = sections.map((s) => s.getBoundingClientRect());
        const ordered = rects.every((r, idx) => idx === 0 || r.top >= rects[idx - 1].bottom - 1);
        const aligned = rects.every((r) => Math.abs(r.left - rects[0].left) <= 1 && Math.abs(r.right - rects[0].right) <= 1);
        return { sw: el.scrollWidth, cw: el.clientWidth, count: sections.length, ordered, aligned };
      });
      expect(layoutMetrics.sw, `Modal com rolagem horizontal em ${vp.name}`).toBeLessThanOrEqual(layoutMetrics.cw + 1);
      expect(layoutMetrics.count).toBe(4);
      expect(layoutMetrics.ordered, `Seções sobrepostas em ${vp.name}`).toBe(true);
      expect(layoutMetrics.aligned, `Seções desalinhadas em ${vp.name}`).toBe(true);
      await expectNoClippedButtons(page, `${vp.name} modal`);
      await assertCleanGeometry(page, `${vp.name} modal`);

      await dialog.getByRole('button', { name: 'Analisar de novo' }).click();
      await expect(dialog.getByText('Nova leitura às 12:30.')).toBeVisible();
      await expect(dialog.getByText(/Sugestão gerada em/)).toHaveAttribute('data-state', 'fresh');
      await expect(dialog.getByRole('heading', { level: 3 })).toHaveCount(2);
      await expect(dialog.getByText('Preparo com status failed')).toHaveCount(0);

      await dialog.getByRole('button', { name: 'Fechar' }).click();
      await expect(dialog).toBeHidden();

      // Incidente resolvido + texto livre sem títulos + botão com rótulo longo simulado
      await buttons.nth(1).click();
      await page.getByRole('menuitem', { name: 'Analisar com a IA' }).click();
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText('HDMI: sem sinal no segundo console.')).toBeVisible();
      await expect(dialog.getByRole('heading', { level: 3 })).toHaveCount(0);
      await dialog.evaluate((el) => {
        const btn = el.querySelector<HTMLButtonElement>('.ai-analysis-actions button');
        if (btn) btn.textContent = 'Analisar novamente este incidente operacional com histórico completo da IA';
      });
      await expectNoClippedButtons(page, `${vp.name} botão longo`);
      await assertCleanGeometry(page, `${vp.name} modal resolvido`);
    });
  }

  test('[MEL-0252][CT-02] Teclado e loading: Enter abre, aguarda carga, Tab alcança "Analisar", foco permanece e Esc devolve o foco', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 768 });
    await setup(page, { saved: false, delayGetMs: 180, delayPostMs: 180 });
    await openSessions(page);

    const opener = page.getByRole('button', { name: /^Ações do incidente / }).first();
    await opener.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('menuitem', { name: 'Analisar com a IA' }).focus();
    await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('status').filter({ hasText: /Carregando análise/ })).toBeVisible();
    const analyze = dialog.getByRole('button', { name: 'Analisar agora' });
    await expect(analyze).toBeDisabled();
    await expect(analyze).toBeEnabled();
    await page.keyboard.press('Tab');
    await expect(analyze).toBeFocused();
    await page.keyboard.press('Enter');
    const busyBtn = dialog.getByRole('button', { name: 'Analisando…' });
    await expect(busyBtn).toHaveAttribute('aria-busy', 'true');
    await expect(dialog.getByText('Nova leitura às 12:30.')).toBeVisible();
    const reanalyze = dialog.getByRole('button', { name: 'Analisar de novo' });
    await expect(reanalyze).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(opener).toBeFocused();
  });

  test('[MEL-0252][CT-03] Erro inicial permite tentar novamente e erro da IA mantém a análise salva e o botão ativo', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const mock = await setup(page, { failInitialGetOnce: true, failPost: true });
    await openSessions(page);

    await page.getByRole('button', { name: /^Ações do incidente / }).first().click();
    await page.getByRole('menuitem', { name: 'Analisar com a IA' }).click();
    const dialog = page.getByRole('dialog');
    await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
    mock.allowLoad();
    await page.getByRole('button', { name: 'Tentar novamente' }).click();
    await expect(dialog.getByRole('heading', { level: 3 }).first()).toHaveText('LINHA DO TEMPO');

    await dialog.getByRole('button', { name: 'Analisar de novo' }).click();
    await expect(dialog.getByRole('alert').filter({ hasText: /IA|analisar/i }).first()).toBeVisible();
    await expect(dialog.getByRole('heading', { level: 3 }).first()).toHaveText('LINHA DO TEMPO');
    await expect(dialog.getByRole('button', { name: 'Analisar de novo' })).toBeEnabled();
    await expectNoClippedButtons(page, 'erro IA celular');
    await assertCleanGeometry(page, 'erro IA celular');
  });

  test('[MEL-0252][CT-04] Com a IA desligada nenhum botão de análise é exibido', async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await setup(page, { aiOn: false });
    await openSessions(page);
    await expect(page.getByRole('heading', { name: 'Incidentes', exact: true })).toBeVisible();
    const incidentMenu = page.getByRole('button', { name: /^Ações do incidente / });
    await expect(incidentMenu).toHaveCount(1);
    await incidentMenu.click();
    await expect(page.getByRole('menuitem', { name: 'Analisar com a IA' })).toHaveCount(0);
  });
});

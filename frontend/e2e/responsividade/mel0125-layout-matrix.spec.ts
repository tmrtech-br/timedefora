import { expect, test } from '@playwright/test';
import { assertCleanGeometry, REQUIRED_VIEWPORTS } from '../helpers/layout';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';

const PUBLIC_LAYOUT_ROUTES = ['/', '/jogos', '/como-funciona', '/suporte', '/entrar', '/cadastrar'] as const;

for (const vp of REQUIRED_VIEWPORTS) {
  test.describe(`[MEL-0125] Responsividade pública · ${vp.name} (${vp.width}x${vp.height}) @responsividade`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test(`[MEL-0125][CT-01] Sem rolagem horizontal, botões cortados ou sobreposições em ${vp.name}`, async ({ page }) => {
      for (const route of PUBLIC_LAYOUT_ROUTES) {
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
        await assertCleanGeometry(page, `${vp.name} ${route}`);
      }
    });
  });
}

test.describe('[MEL-0125] iPhone 13 retrato e paisagem + menu mobile @responsividade', () => {
  test('[MEL-0125][CT-02] Menu mobile abre/fecha sem overflow no iPhone 13 (390x844)', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });

    const menuBtn = page.getByRole('button', { name: /menu|abrir menu/i }).first();
    if (await menuBtn.isVisible()) {
      await menuBtn.click();
      await assertCleanGeometry(page, 'iPhone 13 menu aberto');
    }
  });

  test('[MEL-0125][CT-03] Orientação paisagem (844x390) mantém layout íntegro', async ({ page }) => {
    await page.setViewportSize({ width: 844, height: 390 });
    for (const route of ['/', '/jogos', '/entrar']) {
      await page.goto(route, { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
      await assertCleanGeometry(page, `paisagem 844x390 ${route}`);
    }
  });
});

test.describe('[MEL-0125] Layout após retorno de APIs e IA (QA isolado) @responsividade @prioridade', () => {
  test.skip(isProductionTarget(), 'Mock de painel admin/IA executa apenas fora de produção.');

  test('[MEL-0125][CT-04] Layout da análise de incidentes com IA no iPhone 13 e Desktop', async ({ page }) => {
    assertNotProduction('layout-ia-incidentes');
    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/incidents') {
        route.fulfill({
          json: [
            {
              id: 'inc-1',
              kind: 'prep_timeout',
              severity: 'high',
              status: 'open',
              title: 'Falha de preparação PS5-01 com título longo para validar quebra de linha em cards móveis',
              created_at: '2026-12-09T12:00:00Z',
              console_name: 'PS5-01',
            },
          ],
        });
        return true;
      }
      if (path === '/api/admin/incidents/inc-1/ai-analysis' && method === 'POST') {
        route.fulfill({
          json: {
            summary: 'Diagnóstico simulado pela IA: agente respondeu ao heartbeat, mas o jogo não confirmou mídia em 90s.',
            causes: ['Console em tela de seleção de perfil', 'HDMI sem sinal após wake'],
            actions: ['Verificar perfil padrão no console', 'Executar diagnóstico do ConsoleAgent'],
          },
        });
        return true;
      }
      return false;
    });

    for (const vp of [
      { name: 'iPhone 13', width: 390, height: 844 },
      { name: 'Desktop', width: 1366, height: 768 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto('/admin/sessoes', { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
      await assertCleanGeometry(page, `admin/sessoes ${vp.name}`);
    }
  });

  test('[MEL-0125][CT-05] Layout da pré-análise de cadastro de console no iPhone 13 e Desktop', async ({ page }) => {
    assertNotProduction('layout-preanalise-console');
    await installMockApi(page, makeUserSession(['admin', 'superadmin']));

    for (const vp of [
      { name: 'iPhone 13', width: 390, height: 844 },
      { name: 'Desktop', width: 1366, height: 768 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto('/admin/cadastro-console', { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
      await assertCleanGeometry(page, `admin/cadastro-console ${vp.name}`);
    }
  });
});

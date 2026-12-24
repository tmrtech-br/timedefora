import { expect, test, type Page, type Route } from '@playwright/test';
import { assertNotProduction } from './helpers/env';
import { CONSOLE, mock, open, tab } from './helpers/card504';

// Card 506, P1.5: enviar para análise, publicar e tirar do ar giram no próprio botão. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-publicar'));

const approved = { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, tests_validated: true, pending_windows: [],
  network: { download_mbps: 100, upload_mbps: 50, latency_ms: 10, tested_at: '2026-12-20T00:00:00Z', min_download_mbps: 50, min_upload_mbps: 15, passed: true },
  detections: { missing: 0, submitted: 0, unsent: 0, approved: 1, total: 1 }, publication_games: { offered_count: 1, excluded_games: [] } };
const unsent = { ...approved.detections, unsent: 1 };

async function setup(page: Page, review: Record<string, unknown>, step: number) {
  const posts: string[] = [];
  await mock(page, { draftStep: step, review });
  await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, (route) => route.fulfill({ json: { run: null,
    validation: { validated_at: '2026-12-20T00:00:00Z', connection_status: 'online', method: 'simulated' } } }));
  const slow = async (route: Route) => {
    posts.push(new URL(route.request().url()).pathname.split(`${CONSOLE}/`)[1]);
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await route.fulfill({ json: { is_published: true } });
  };
  for (const action of ['submit', 'withdraw', 'publish', 'unpublish', 'launch-scripts/submit']) {
    await page.route(`**/api/owner/consoles/${CONSOLE}/${action}`, slow);
  }
  return posts;
}

async function spins(page: Page, idle: string, busy: string) {
  const button = page.getByRole('button', { name: new RegExp(`^(${idle}|${busy})`) });
  await button.click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(busy)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  await expect(button).toBeDisabled();
  await expect(page.locator('#validacao button[aria-busy="true"]')).toHaveCount(1);
}

const cases = [
  { name: 'enviar para análise', review: { status: 'draft', missing: [] }, step: 6, idle: 'Enviar para análise', busy: 'Enviando…', posts: ['submit'] },
  { name: 'cancelar envio', review: { status: 'submitted', missing: [] }, step: 6, idle: 'Cancelar envio para editar', busy: 'Cancelando…', posts: ['withdraw'] },
  { name: 'publicar', review: approved, step: 8, idle: 'Publicar para aluguel', busy: 'Publicando…', posts: ['publish'] },
  { name: 'tirar do ar', review: { ...approved, is_published: true }, step: 8, idle: 'Tirar do ar$', busy: 'Tirando do ar…', posts: ['unpublish'] },
  { name: 'enviar reconhecimento', review: { ...approved, detections: unsent }, step: 8, idle: 'Enviar reconhecimento para aprovação', busy: 'Enviando…',
    posts: ['launch-scripts/submit'] },
];

for (const item of cases) {
  test(`proprietário: ${item.name}`, async ({ page }) => {
    const posts = await setup(page, item.review, item.step);
    await open(page);
    await tab(page, item.step === 6 ? 'Revisão' : 'Detectar jogo').click();
    await spins(page, item.idle, item.busy);
    await expect.poll(() => posts).toEqual(item.posts);
  });
}

test('proprietário: tirar do ar e enviar para aprovação', async ({ page }) => {
  const posts = await setup(page, { ...approved, is_published: true, detections: unsent }, 8);
  await open(page);
  await tab(page, 'Detectar jogo').click();
  const button = page.getByRole('button', { name: /^(Tirar do ar e enviar|Enviando)/ });
  await button.click();
  await page.getByRole('dialog').getByRole('button', { name: 'Tirar do ar e enviar para aprovação' }).click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.locator('[data-spinner]')).toBeVisible();
  await expect.poll(() => posts).toEqual(['launch-scripts/submit', 'unpublish']);
});

test('proprietário: tentar publicar de novo depois de console ocupado', async ({ page }) => {
  await setup(page, approved, 8);
  let attempts = 0;
  await page.route(`**/api/owner/consoles/${CONSOLE}/publish`, async (route) => {
    if (++attempts === 1) return route.fulfill({ status: 409, json: { code: 'operation_busy', detail: 'Console ocupado.', retry_after: 2 } });
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return route.fulfill({ json: { is_published: true } });
  });
  await open(page);
  await tab(page, 'Detectar jogo').click();
  await page.getByRole('button', { name: 'Publicar para aluguel' }).click();
  const retry = page.getByRole('button', { name: /^(Tentar novamente|Publicando)/ }).last();
  await expect(retry).toBeEnabled({ timeout: 8000 });
  const only = page.getByRole('button', { name: /^Tentar novamente/ });
  await only.click();
  const spinning = page.locator('#validacao button[aria-busy="true"]');
  await expect(spinning).toHaveCount(1);
  await expect(spinning).toContainText('Publicando…');
  await expect.poll(() => attempts).toBe(2);
});

import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const when = '2026-12-20T15:00:00Z';
const ticket = { id: 't1', subject: 'Controle não respondeu', category: 'sessao', status: 'open', updated_at: when };
const data: Record<string, unknown> = {
  '/api/support/tickets': [ticket],
  '/api/support/tickets/t1': { ...ticket, attachments: [], messages: [{ id: 'm1', body: 'Travou.', is_staff: false, author: 'usuario_qa', created_at: when }] },
  '/api/me/payments': [{ id: 'p1', status: 'approved', method: 'pix', provider: 'simulated', amount_cents: 1500, refunded_cents: 0, created_at: when, reservation_code: 'LP-1', game_title: 'Astro Bot' }],
  '/api/me/queues': [{ id: 'a', code: 'LP-a', mode: 'queue', minutes: 30, starts_at: when, ends_at: when, server_time: when, game: { title: 'Astro Bot', slug: 'a' },
    console_name: 'PS5', console_id: 'a', session: null, queue: { position: 2, status: 'waiting' }, public_queue: [] }],
  '/api/me/input-bindings': { keys: null, mouse_look: true, mouse_sensitivity: 1, show_stream_stats: false },
};

// Botões, campos e linhas clicáveis. Link no meio de um texto não conta.
const TARGETS = 'main :is(button, select, summary, input:not([type=hidden]):not([type=file]), textarea, a.btn, a[class*="howLink"])';

for (const route of ['/como-funciona', '/suporte', '/minhas-filas', '/pagamentos', '/controles']) {
  test(`${route}: letras de 12 px ou mais e alvos de 44 px no celular`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await installMockApi(page, makeUserSession(), async ({ route: request, path }) => {
      if (!(path in data)) return false;
      await request.fulfill({ json: data[path] });
      return true;
    });
    await page.goto(route);
    await expect(page.locator('main h1')).toBeVisible();
    await expect(page.locator('main .skeleton')).toHaveCount(0);
    if (route === '/controles') {
      for (const name of ['Botões', 'Durante a partida', 'Mouse (câmera)']) await page.getByRole('button', { name, exact: true }).click();
    }
    if (route === '/suporte') await expect(page.getByText('Controle não respondeu')).toBeVisible();

    const problems = () => page.evaluate((selector) => {
      const small = [...document.querySelectorAll<HTMLElement>('main *, dialog *')].filter((el) => el.checkVisibility()
        && [...el.childNodes].some((node) => node.nodeType === 3 && node.textContent!.trim()) && parseFloat(getComputedStyle(el).fontSize) < 12)
        .map((el) => `fonte ${getComputedStyle(el).fontSize}: ${el.textContent!.trim().slice(0, 30)}`);
      const low = [...document.querySelectorAll<HTMLElement>(`${selector}, dialog button`)].filter((el) => el.checkVisibility())
        // Caixa e interruptor valem pelo rótulo inteiro, que também é clicável.
        .map((el) => ({ el, box: (el.matches('input[type=checkbox], input[type=radio]') ? el.closest('label') ?? el : el).getBoundingClientRect() }))
        .filter(({ box }) => box.height > 0 && box.height < 43.5)
        .map(({ el, box }) => `alvo ${Math.round(box.height)}px: <${el.tagName.toLowerCase()} class="${el.className}"> ${(el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 30)}`);
      return [...small, ...new Set(low)];
    }, TARGETS);

    expect(await problems()).toEqual([]);
    if (route === '/suporte') {
      await page.getByRole('button', { name: /^Controle não respondeu/ }).click();
      await expect(page.getByRole('dialog').getByText('Travou.')).toBeVisible();
      expect(await problems()).toEqual([]);
    }
  });
}

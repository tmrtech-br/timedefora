import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const CONSOLE_ID = 'console-bug0055';
const ACK_KEY = `timedefora:console-guide:/owner/consoles/${CONSOLE_ID}`;

async function mockOwnerDetectFlow(page: Page) {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/features') {
      return route.fulfill({ json: { controls_menu_enabled: false } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'owner-1',
            username: 'dono',
            email: 'dono@example.com',
            roles: ['owner'],
            mfa_enabled: false,
            mfa_verified: false,
            unread_notifications: 0,
          },
        },
      });
    }
    if (path === '/api/owner/program-terms') {
      return route.fulfill({
        json: {
          id: 'terms-1',
          version: '1.0',
          title: 'Termos do programa',
          body: '',
          published_at: '2026-01-01T00:00:00Z',
          sections: [],
          accepted_at: '2026-01-01T00:00:00Z',
          is_owner: true,
          is_staff: false,
        },
      });
    }
    if (path === '/api/owner/consoles') {
      return route.fulfill({
        json: [
          {
            id: CONSOLE_ID,
            code: 'PS4-55',
            name: 'PS4 Sala',
            platform_code: 'PS4',
            review_status: 'approved',
            is_published: false,
            approved_at: '2026-01-01T00:00:00Z',
            status: 'offline',
          },
        ],
      });
    }
    if (path === '/api/owner/psn-accounts') {
      return route.fulfill({ json: [] });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/review`) {
      return route.fulfill({
        json: {
          status: 'approved',
          notes: '',
          submitted_at: null,
          reviewed_at: '2026-01-01T00:00:00Z',
          approved_at: '2026-01-01T00:00:00Z',
          is_published: false,
          agent_linked: true,
          pending: {},
          missing: [],
          pending_windows: [],
          tests_validated: true,
          setup: { connection: true, psn: true, games: true, price: true, availability: true },
          detections: { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 },
        },
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/launch-scripts`) {
      return route.fulfill({
        json: {
          console: { id: CONSOLE_ID, name: 'PS4 Sala', platform_code: 'PS4' },
          games: [
            {
              game_id: 'game-1',
              title: 'Jogo Teste',
              slug: 'jogo-teste',
              steps: [],
              images: {},
              updated_at: null,
              title_id: null,
              title_name: null,
              settle_seconds: null,
              evidence_png: null,
              detected_at: null,
            },
          ],
          agent_ready: true,
          buttons: ['cross', 'ps'],
          psn_online_id: 'TimeDeFora',
        },
      });
    }

    return route.fulfill({ json: {} });
  });
}

async function openDetectStep(page: Page) {
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('button', { name: /Detectar jogo/ }).first().click();
  await expect(page.getByRole('button', { name: 'Como deixar o console' })).toBeVisible();
}

test.describe('BUG-0055: confirmação do guia "Como deixar o console"', () => {
  test('só libera reconhecimento ao marcar o check e clicar em "Entendi, reconhecer jogos"', async ({ page }) => {
    await mockOwnerDetectFlow(page);
    await openDetectStep(page);

    const trigger = page.getByRole('button', { name: 'Como deixar o console' });
    const detectBtn = page.getByRole('button', { name: 'Reconhecer jogo', exact: true });
    await expect(detectBtn).toBeDisabled();

    // 1. Marcar o check e fechar no botão Fechar -> não libera e desfaz a marcação
    // botão pulsa (animação): sem estabilidade
    await trigger.click({ force: true });
    const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    const toggle = dialog.getByRole('switch', { name: /Li e entendi/ });
    const confirmBtn = dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' });

    await expect(toggle).not.toBeChecked();
    await expect(confirmBtn).toBeDisabled();

    await toggle.check();
    // Cooldown de 5 s ao abrir o guia torna o timeout padrão de 5 s justo.
    await expect(confirmBtn).toBeEnabled({ timeout: 10_000 });
    await expect(detectBtn).toBeDisabled();

    await dialog.getByRole('button', { name: 'Fechar', exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(detectBtn).toBeDisabled();
    expect(await page.evaluate((k) => window.localStorage.getItem(k), ACK_KEY)).toBeNull();

    // 2. Reabrir -> check começa desmarcado; marcar e pressionar Esc -> não libera e desfaz
    // botão pulsa (animação): sem estabilidade
    await trigger.click({ force: true });
    await expect(toggle).not.toBeChecked();
    await expect(confirmBtn).toBeDisabled();

    await toggle.check();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(detectBtn).toBeDisabled();

    // 3. Reabrir -> check desmarcado; marcar e clicar fora -> não fecha nem libera
    // botão pulsa (animação): sem estabilidade
    await trigger.click({ force: true });
    await expect(toggle).not.toBeChecked();
    await toggle.check();
    await page.mouse.click(5, 5);
    await expect(dialog).toBeVisible();
    await expect(detectBtn).toBeDisabled();

    // 4. Clicar em "Entendi, reconhecer jogos" -> confirma e libera
    await confirmBtn.click();
    await expect(dialog).toBeHidden();
    await expect(detectBtn).toBeEnabled();
    await expect(page.getByText('Confirmado: você sabe como deixar o console. Pode reconhecer os jogos.')).toBeVisible();

    // 5. Reabrir após confirmação legítima -> check começa desmarcado e fechar não perde confirmação
    // botão pulsa (animação): sem estabilidade
    await trigger.click({ force: true });
    await expect(toggle).not.toBeChecked();
    await expect(confirmBtn).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(detectBtn).toBeEnabled();
  });

  test('funciona em viewport mobile de 390 px sem vazamento horizontal', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockOwnerDetectFlow(page);
    await openDetectStep(page);

    const trigger = page.getByRole('button', { name: 'Como deixar o console' });
    const detectBtn = page.getByRole('button', { name: 'Reconhecer jogo', exact: true });
    await expect(detectBtn).toBeDisabled();

    // botão pulsa (animação): sem estabilidade
    await trigger.click({ force: true });
    const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    const toggle = dialog.getByRole('switch', { name: /Li e entendi/ });
    const confirmBtn = dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' });

    await expect(dialog).toBeVisible();
    const fitsDialog = await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth);
    expect(fitsDialog).toBe(true);

    const btnBox = await confirmBtn.boundingBox();
    expect(btnBox).not.toBeNull();
    expect(btnBox!.x + btnBox!.width).toBeLessThanOrEqual(390);

    await toggle.check();
    await confirmBtn.click();
    await expect(dialog).toBeHidden();
    await expect(detectBtn).toBeEnabled();
  });
});

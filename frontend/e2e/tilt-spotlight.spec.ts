import { expect, test } from '@playwright/test';

test.describe('TiltSpotlight nos cards de jogos', () => {
  test('hover com ponteiro fino aplica transform e spotlight, e clique abre o jogo', async ({ page }) => {
    await page.goto('/jogos');
    const card = page.locator('.game-card').first();
    await expect(card).toBeVisible();

    const box = await card.boundingBox();
    expect(box).not.toBeNull();

    // Move para o quadrante superior direito do card para garantir inclinacao nao nula
    await page.mouse.move(box!.x + box!.width * 0.85, box!.y + box!.height * 0.2);

    await expect(card).toHaveAttribute('data-tilting', 'true');
    const transform = await card.evaluate((el) => getComputedStyle(el).transform);
    expect(transform).not.toBe('none');

    // Sai do card e confirma reset
    await page.mouse.move(0, 0);
    await expect(card).not.toHaveAttribute('data-tilting', 'true');

    // Clique no link de detalhes continua abrindo a pagina do jogo
    const detailsLink = card.locator('.btn-card');
    const href = await detailsLink.getAttribute('href');
    expect(href).toMatch(/^\/jogos\/.+/);
    await detailsLink.click();
    await expect(page).toHaveURL(new RegExp(`${href!.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`));
  });

  test('prefers-reduced-motion: reduce nao aplica transform nem spotlight', async ({ browser }) => {
    const context = await browser.newContext({ reducedMotion: 'reduce' });
    const page = await context.newPage();
    await page.goto('/jogos');

    const card = page.locator('.game-card').first();
    await expect(card).toBeVisible();
    const box = await card.boundingBox();
    expect(box).not.toBeNull();

    await page.mouse.move(box!.x + box!.width * 0.8, box!.y + box!.height * 0.25);

    await expect(card).not.toHaveAttribute('data-tilting', 'true');
    const transform = await card.evaluate((el) => getComputedStyle(el).transform);
    expect(transform).toBe('none');

    await context.close();
  });

  test('dispositivo sem hover (toque) nao aplica transform nem spotlight', async ({ browser }) => {
    const context = await browser.newContext({
      hasTouch: true,
      isMobile: true,
      viewport: { width: 390, height: 844 },
    });
    const page = await context.newPage();
    await page.goto('/jogos');

    const card = page.locator('.game-card').first();
    await expect(card).toBeVisible();
    await card.dispatchEvent('pointermove', { pointerType: 'touch', clientX: 100, clientY: 120 });

    await expect(card).not.toHaveAttribute('data-tilting', 'true');
    const transform = await card.evaluate((el) => getComputedStyle(el).transform);
    expect(transform).toBe('none');

    await context.close();
  });
});

import { expect, test } from '@playwright/test';

const ADMIN_EMAIL = process.env.E2E_ADMIN_EMAIL;
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD;

test('novo jogo preenche metadados pelo IGDB, evita resposta obsoleta, preserva edição manual e funciona em 429', async ({ page }) => {
  test.skip(!ADMIN_EMAIL || !ADMIN_PASSWORD, 'Defina E2E_ADMIN_EMAIL e E2E_ADMIN_PASSWORD para executar.');

  await page.goto('/entrar?proximo=/admin/jogos');
  await page.getByLabel(/E-mail/).fill(ADMIN_EMAIL!);
  await page.getByLabel(/Senha/).fill(ADMIN_PASSWORD!);
  await page.getByRole('button', { name: 'Entrar', exact: true }).click();
  await page.waitForURL(/\/admin\/jogos/);

  await page.route('**/api/games/title-suggestions*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        titles: ['God of War Ragnarök', 'Astro Bot', 'Jogo Sem Metadado'],
        total: 3,
        has_more: false,
        system_total: 0,
      }),
    });
  });

  await page.route('**/api/admin/games/title-metadata*', async (route) => {
    const url = new URL(route.request().url());
    const title = url.searchParams.get('title') ?? '';
    if (title === 'God of War Ragnarök') {
      // Simula resposta lenta para validar cancelamento/descarte em seleção rápida
      await new Promise((r) => setTimeout(r, 400));
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          found: true,
          source: 'igdb',
          external_id: '112875',
          title: 'God of War Ragnarök',
          slug: 'god-of-war-ragnarok',
          short_description: 'Resposta obsoleta de God of War',
          description: 'Descrição antiga',
          cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co5s5v.jpg',
          banner_url: 'https://images.igdb.com/igdb/image/upload/t_1080p/ar1.jpg',
          trailer_url: 'https://www.youtube.com/watch?v=EE-4GvjKcfs',
          platform_codes: ['PS5', 'PS4'],
          genres: ['Ação'],
          age_rating: '18',
          release_date: '2022-11-09',
          requirements: '',
        }),
      });
      return;
    }
    if (title === 'Astro Bot') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          found: true,
          source: 'igdb',
          external_id: '305152',
          title: 'Astro Bot',
          slug: 'astro-bot',
          short_description: 'Aventura espacial para PS5.',
          description: 'Descrição oficial do Astro Bot.',
          cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co8912.jpg',
          banner_url: null,
          trailer_url: null,
          platform_codes: ['PS5'],
          genres: ['Plataforma', 'Aventura'],
          age_rating: 'L',
          release_date: '2024-09-06',
          requirements: '',
        }),
      });
      return;
    }
    await route.fulfill({
      status: 429,
      contentType: 'application/json',
      body: JSON.stringify({ code: 'rate_limited', detail: 'Limite de consultas ao IGDB atingido.' }),
    });
  });

  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const dialog = page.getByRole('dialog', { name: 'Novo jogo' });
  await expect(dialog).toBeVisible();

  const titleInput = dialog.getByRole('combobox');
  await titleInput.click();
  await dialog.getByRole('option', { name: 'God of War Ragnarök' }).dispatchEvent('mousedown');
  await titleInput.click();
  await dialog.getByRole('option', { name: 'Astro Bot' }).dispatchEvent('mousedown');

  await expect(dialog.getByText('Metadados do IGDB aplicados')).toBeVisible();
  await expect(dialog.getByLabel(/Slug/)).toHaveValue('astro-bot');
  await expect(dialog.getByLabel(/Frase de destaque/)).toHaveValue('Aventura espacial para PS5.');
  await expect(dialog.getByLabel(/Banner/)).toHaveValue('');
  await expect(dialog.getByLabel(/Duração mínima/)).toHaveValue('10');
  await expect(dialog.getByLabel(/Duração máxima/)).toHaveValue('120');

  // Edita slug à mão e seleciona um título que dá 429: slug manual mantido e erro não bloqueia cadastro
  await dialog.getByLabel(/Slug/).fill('slug-manual-admin');
  await titleInput.click();
  await dialog.getByRole('option', { name: 'Jogo Sem Metadado' }).dispatchEvent('mousedown');
  await expect(dialog.getByText(/Limite de consultas ao IGDB/)).toBeVisible();
  await expect(dialog.getByLabel(/Slug/)).toHaveValue('slug-manual-admin');
  await expect(dialog.getByRole('button', { name: 'Cadastrar' })).toBeEnabled();
});

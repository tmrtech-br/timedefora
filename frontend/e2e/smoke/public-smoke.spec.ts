import { expect, test } from '@playwright/test';
import { PublicPage } from '../pages/PublicPage';

const PUBLIC_PATHS = [
  '/',
  '/jogos',
  '/como-funciona',
  '/alugue-seu-console',
  '/suporte',
  '/entrar',
  '/cadastrar',
  '/termos',
  '/privacidade',
  '/politica-cancelamento',
  '/conta-excluida',
] as const;

test.describe('[SMOKE] Disponibilidade e navegação pública somente leitura @smoke @publico', () => {
  test('[SMOKE][CT-01] Rotas públicas respondem HTTP 200 com H1 visível e sem chamadas de escrita', async ({ page }) => {
    const blockedNonGet: string[] = [];
    const failedResponses: string[] = [];

    await page.route('**/*', (route) => {
      const method = route.request().method().toUpperCase();
      if (method !== 'GET') {
        blockedNonGet.push(`${method} ${route.request().url()}`);
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });

    page.on('response', (res) => {
      if (res.status() >= 500) {
        failedResponses.push(`${res.status()} ${new URL(res.url()).pathname}`);
      }
    });

    const pub = new PublicPage(page);
    for (const path of PUBLIC_PATHS) {
      await pub.goto(path);
    }

    expect(blockedNonGet, 'Requisições não-GET detectadas em navegação pública').toEqual([]);
    expect(failedResponses, 'Respostas 5xx detectadas em rotas públicas').toEqual([]);
  });

  test('[SMOKE][CT-02] Endpoint /api/health responde operacional', async ({ request, baseURL }) => {
    const res = await request.get(`${baseURL}/api/health`);
    expect(res.ok()).toBe(true);
    const body = await res.json();
    expect(body).toMatchObject({ status: 'ok', database: true });
  });
});

import { expect, test, type Page } from '@playwright/test';

// BUG #258: no iPhone 13 a página ficava maior que a área visível (zoom do iOS em campo abaixo de 16px).
// Somente leitura: tudo que não é GET é bloqueado. Rotas logadas usam sessão simulada; a API não é chamada.
export type Phone = { name: string; width: number; height: number };

export const PUBLIC_ROUTES = ['/', '/jogos', '/como-funciona', '/alugue-seu-console', '/suporte', '/entrar', '/cadastrar', '/recuperar-senha', '/termos', '/privacidade'];
export const LOGGED_ROUTES = ['/notificacoes', '/pagamentos', '/sessoes', '/sessoes/historico', '/minhas-filas', '/favoritos'];

const TEXT_CONTROLS = "input:not([type='checkbox'], [type='radio'], [type='range'], [type='color'], [type='file'], [type='button'], [type='submit'], [type='reset'], [type='image'], [type='hidden']), select, textarea";

// Nomes longos de propósito: o cabeçalho e o menu precisam caber com eles.
const USER = {
  id: 'u-bug258', full_name: 'Jogadora Com Nome Completo Bem Comprido Para Teste', username: 'jogadora_nome_comprido_teste',
  email: 'jogadora.email.muito.longo@exemplo.com.br', status: 'active', avatar_url: null, email_verified: true, roles: ['user'],
  mfa_enabled: false, mfa_verified: false, has_password: true, terms_pending: false, unread_notifications: 3,
  marketing_opt_in: false, created_at: '2026-01-01T00:00:00Z',
};

async function readOnly(page: Page, logged: boolean) {
  await page.route('**/*', (route) => {
    const req = route.request();
    if (req.method() !== 'GET') return route.abort('blockedbyclient');
    if (!logged || !new URL(req.url()).pathname.startsWith('/api/')) return route.continue();
    if (new URL(req.url()).pathname === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: USER } });
    return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
}

/** Elementos visíveis que passam da borda direita sem um contêiner com rolagem própria que os contenha. */
async function overflow(page: Page) {
  return page.evaluate(() => {
    const cw = document.documentElement.clientWidth;
    const out: string[] = [];
    for (const el of Array.from(document.querySelectorAll('body *'))) {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || r.right <= cw + 0.5 || r.left >= cw) continue;
      let clipped = false;
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        if (getComputedStyle(a).overflowX !== 'visible' && a.getBoundingClientRect().right <= cw + 0.5) { clipped = true; break; }
      }
      if (!clipped) out.push(`${el.tagName.toLowerCase()}.${String(el.className).slice(0, 40)} → ${Math.round(r.right)}px`);
    }
    return { scrollWidth: document.documentElement.scrollWidth, clientWidth: cw, out: out.slice(0, 5) };
  });
}

export async function controlFontSizes(page: Page) {
  return page.locator(TEXT_CONTROLS).evaluateAll((els) => els
    .filter((e) => e.getClientRects().length > 0)
    .map((e) => ({ id: e.id || (e as HTMLInputElement).name || e.tagName, size: parseFloat(getComputedStyle(e).fontSize) })));
}

/** Largura do texto com a fonte do campo, para saber se cabe sem cortar. */
async function textFits(page: Page, selector: string, text: string) {
  return page.locator(selector).first().evaluate((el, value) => {
    const cs = getComputedStyle(el);
    const probe = document.createElement('span');
    for (const k of ['fontFamily', 'fontSize', 'fontWeight', 'letterSpacing', 'fontVariantNumeric'] as const) probe.style[k] = cs[k];
    Object.assign(probe.style, { position: 'absolute', whiteSpace: 'pre', visibility: 'hidden' });
    probe.textContent = value;
    document.body.append(probe);
    const need = Math.ceil(probe.getBoundingClientRect().width);
    probe.remove();
    const room = (el as HTMLElement).clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    return { need, room };
  }, text);
}

async function open(page: Page, path: string) {
  const response = await page.goto(path, { waitUntil: 'domcontentloaded' });
  expect(response?.ok(), `HTTP em ${path}`).toBe(true);
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 30_000 });
}

async function checkRoutes(page: Page, routes: string[]) {
  for (const path of routes) {
    await open(page, path);
    const o = await overflow(page);
    expect(o.scrollWidth, `${path}: ${o.scrollWidth}px > ${o.clientWidth}px`).toBeLessThanOrEqual(o.clientWidth);
    expect(o.out, `${path}: elementos além da borda`).toEqual([]);
    for (const c of await controlFontSizes(page)) {
      expect(c.size, `${path}: campo ${c.id} com ${c.size}px dá zoom no iOS`).toBeGreaterThanOrEqual(16);
    }
  }
}

export function phoneTests(engine: string, phones: Phone[]) {
  for (const vp of phones) {
    test.describe(`BUG-258 ${engine} · ${vp.name}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, isMobile: true, hasTouch: true });

      test('rotas públicas sem largura excedente e campos com 16px (sem zoom do iOS)', async ({ page }) => {
        await readOnly(page, false);
        await checkRoutes(page, PUBLIC_ROUTES);
      });

      test('rotas logadas (sessão simulada) sem largura excedente e campos com 16px', async ({ page }) => {
        await readOnly(page, true);
        await checkRoutes(page, LOGGED_ROUTES);
      });

      test('filtro de data: placeholder cabe e calendário fica na tela', async ({ page }) => {
        await readOnly(page, true);
        await open(page, '/pagamentos');
        const more = page.getByRole('button', { name: /Mais filtros/ });
        if (await more.isVisible()) await more.click();
        // O motor mede o texto no próprio campo: com o formato do placeholder ele não pode rolar por dentro.
        const fit = await page.locator('.date-input input').first().evaluate((el) => {
          const input = el as HTMLInputElement;
          const before = input.value;
          input.value = 'dd/mm/aaaa';
          const size = { scroll: input.scrollWidth, client: input.clientWidth };
          input.value = before;
          return size;
        });
        expect(fit.scroll, `placeholder precisa de ${fit.scroll}px e tem ${fit.client}px`).toBeLessThanOrEqual(fit.client);
        await page.getByRole('button', { name: 'Abrir calendário · Data inicial' }).click();
        const calendar = page.locator('.date-calendar');
        await expect(calendar).toBeVisible();
        const box = (await calendar.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(vp.width);
        await calendar.getByRole('combobox', { name: 'Mês' }).selectOption({ label: 'Fevereiro' });
        const month = await textFits(page, '.date-calendar-head select', 'Fevereiro');
        expect(month.need, `mês precisa de ${month.need}px e tem ${month.room}px`).toBeLessThanOrEqual(month.room);
        const o = await overflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.clientWidth);
      });

      test('menu lateral aberto cabe na tela', async ({ page }) => {
        await readOnly(page, true);
        await open(page, '/notificacoes');
        const toggle = page.getByRole('banner').getByRole('button', { name: 'Abrir menu' });
        if (!(await toggle.isVisible())) test.skip(true, 'menu lateral fixo nesta largura');
        await toggle.click();
        const sidebar = page.getByRole('complementary', { name: 'Menu do jogador' });
        await expect(sidebar).toBeVisible();
        const box = (await sidebar.boundingBox())!;
        expect(box.x + box.width).toBeLessThanOrEqual(vp.width);
        expect(box.y + box.height).toBeLessThanOrEqual(vp.height + 0.5);
        const o = await overflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.clientWidth);
      });
    });
  }
}

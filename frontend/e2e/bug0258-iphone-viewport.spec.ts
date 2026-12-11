import { expect, test, type Page } from '@playwright/test';

// BUG #258: no iPhone 13 a página ficava maior que a área visível. Somente leitura: bloqueia tudo que não é GET.
const PHONES = [
  { name: '375x667', width: 375, height: 667 },
  { name: '390x844 retrato', width: 390, height: 844 },
  { name: '844x390 paisagem', width: 844, height: 390 },
  { name: '430x932', width: 430, height: 932 },
] as const;

const ROUTES = ['/', '/jogos', '/como-funciona', '/alugue-seu-console', '/suporte', '/entrar', '/cadastrar', '/recuperar-senha', '/termos', '/privacidade'] as const;

const TEXT_CONTROLS = "input:not([type='checkbox'], [type='radio'], [type='range'], [type='color'], [type='file'], [type='button'], [type='submit'], [type='reset'], [type='image'], [type='hidden']), select, textarea";

async function readOnly(page: Page) {
  await page.route('**/*', (route) => (route.request().method() === 'GET' ? route.continue() : route.abort('blockedbyclient')));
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

async function controlFontSizes(page: Page) {
  return page.locator(TEXT_CONTROLS).evaluateAll((els) => els
    .filter((e) => e.getClientRects().length > 0)
    .map((e) => ({ id: e.id || (e as HTMLInputElement).name || e.tagName, size: parseFloat(getComputedStyle(e).fontSize) })));
}

async function open(page: Page, path: string) {
  const response = await page.goto(path, { waitUntil: 'domcontentloaded' });
  expect(response?.ok(), `HTTP em ${path}`).toBe(true);
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
}

for (const vp of PHONES) {
  test.describe(`BUG-258 iPhone · ${vp.name}`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, isMobile: true, hasTouch: true });

    test('rotas sem largura excedente e campos com 16px (sem zoom do iOS)', async ({ page }) => {
      await readOnly(page);
      for (const path of ROUTES) {
        await open(page, path);
        const o = await overflow(page);
        expect(o.scrollWidth, `${path}: ${o.scrollWidth}px > ${o.clientWidth}px`).toBeLessThanOrEqual(o.clientWidth);
        expect(o.out, `${path}: elementos além da borda`).toEqual([]);
        for (const c of await controlFontSizes(page)) {
          expect(c.size, `${path}: campo ${c.id} com ${c.size}px dá zoom no iOS`).toBeGreaterThanOrEqual(16);
        }
      }
    });

    test('menu lateral aberto cabe na tela', async ({ page }) => {
      await readOnly(page);
      await open(page, '/');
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

test.describe('BUG-258 desktop mantém a fonte dos campos', () => {
  test.use({ viewport: { width: 1366, height: 768 } });
  test('campos seguem com 14px com mouse', async ({ page }) => {
    await readOnly(page);
    await open(page, '/entrar');
    const sizes = await controlFontSizes(page);
    expect(sizes.length).toBeGreaterThan(0);
    for (const c of sizes) expect(c.size, `campo ${c.id}`).toBe(14);
  });
});

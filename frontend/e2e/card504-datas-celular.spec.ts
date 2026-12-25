import { expect, test, type Page } from '@playwright/test';
import { mock, open } from './helpers/card504';

/** Card 504: os campos de data e hora do período mostram o texto inteiro em qualquer tela. API simulada. */
const clipped = (page: Page) => page.locator('.owner-game-window input').evaluateAll((inputs) => (inputs as HTMLInputElement[]).flatMap((input) => {
  const style = getComputedStyle(input);
  // `font` abreviado vem vazio quando há `tabular-nums`: monta com as partes.
  const font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  let needed: number;
  if (input.type === 'time') {
    // O campo nativo de hora tem largura própria: mede um igual sem a largura imposta pela grade.
    const copy = input.cloneNode() as HTMLInputElement;
    copy.style.cssText = `position:absolute;width:auto;min-width:0;font:${font};padding:${style.padding};border:${style.border}`;
    input.after(copy);
    needed = copy.offsetWidth - input.offsetWidth;
    copy.remove();
  } else {
    const context = document.createElement('canvas').getContext('2d')!;
    context.font = font;
    context.letterSpacing = style.letterSpacing === 'normal' ? '0px' : style.letterSpacing;
    needed = context.measureText(input.placeholder).width - (input.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
  }
  return needed > 0.5 ? [`${input.getAttribute('aria-label')}: faltam ${Math.ceil(needed)}px`] : [];
}));

for (const touch of [true, false]) {
  test.describe(touch ? 'com toque' : 'com mouse', () => {
    test.use({ hasTouch: touch, isMobile: touch });
    for (const [width, height] of [[360, 640], [390, 844], [820, 1180], [844, 390], [1440, 900]]) {
      test(`período do jogo ${width}x${height}: data e hora sem corte e sem rolagem lateral`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await mock(page, { draftStep: 3, setup: { connection: true, psn: true } });
        await open(page);
        await expect(page.getByRole('button', { name: 'Adicionar período do jogo' })).toBeVisible();
        await page.evaluate(() => document.fonts.ready);
        expect(await clipped(page)).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      });
    }
  });
}

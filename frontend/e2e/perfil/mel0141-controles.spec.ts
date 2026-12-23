import { expect, test } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';
import { DEFAULT_KEYS } from '../../src/lib/keymap';

for (const [device, width, height] of [['desktop', 1440, 1000], ['tablet', 820, 1180], ['celular', 390, 844]] as const) {
  test(`MEL-0141 grade, remapeamento e persistência — ${device}`, async ({ page }) => {
    assertNotProduction('mel0141');
    await page.setViewportSize({ width, height });
    let stored: Record<string, unknown> = { keys: null, mouse_look: true, mouse_sensitivity: 1, show_stream_stats: false };
    const writes: Record<string, unknown>[] = [];
    let resets = 0;
    await installMockApi(page, makeUserSession(), async ({ route, path: endpoint, method }) => {
      if (endpoint !== '/api/me/input-bindings') return false;
      if (method === 'PUT') { stored = route.request().postDataJSON(); writes.push(stored); }
      if (method === 'DELETE') { resets++; stored = { keys: null, mouse_look: true, mouse_sensitivity: 1, show_stream_stats: false }; }
      await route.fulfill({ json: stored }); return true;
    });
    await page.goto('/controles');
    await expect(page.getByRole('button', { name: 'Salvar controles' })).toBeVisible();
    await expect(page.locator('.kb-key')).toHaveCount(24);
    const output = path.resolve(__dirname, '../../../output');
    fs.mkdirSync(output, { recursive: true });
    const phase = process.env.MEL0141_CAPTURE || 'depois';
    await page.screenshot({ path: path.join(output, `mel0141-${phase}-${device}.png`), fullPage: true });
    if (phase === 'antes') return;
    const titles = ['Botões', 'Gatilhos', 'Direcional', 'Analógico esquerdo (andar)', 'Analógico direito (câmera)', 'Durante a partida', 'Mouse (câmera)'];
    const groups = titles.map(title => page.locator('.kb-group').filter({ has: page.getByRole('heading', { name: title, exact: true }) }));
    for (const group of groups) await expect(group).toHaveCount(1);
    if (device === 'desktop') {
      const boxes = await Promise.all(groups.map(group => group.boundingBox()));
      const [buttons, triggers, dpad, left, right, during, mouse] = boxes.map(box => box!);
      for (const box of [triggers, dpad, left]) {
        expect(box.y).toBeCloseTo(buttons.y, 0);
        expect(box.width).toBeCloseTo(buttons.width, 0);
        expect(box.height).toBeCloseTo(buttons.height, 0);
      }
      expect(right.x).toBeCloseTo(buttons.x, 0);
      expect(during.x).toBeCloseTo(triggers.x, 0);
      expect(mouse.x).toBeCloseTo(dpad.x, 0);
      expect(mouse.x + mouse.width).toBeCloseTo(left.x + left.width, 0);
      expect(right.y).toBeCloseTo(mouse.y, 0);
      expect(during.y).toBeCloseTo(mouse.y, 0);
      expect(mouse.y).toBeGreaterThan(buttons.y + buttons.height);
    } else {
      const columns = await page.locator('.kb-groups').evaluate(el => getComputedStyle(el).gridTemplateColumns.split(' ').length);
      expect(columns).toBe(device === 'tablet' ? 2 : 1);
    }
    const triggers = groups[1];
    if (device === 'celular') await triggers.getByRole('button', { name: 'Gatilhos', exact: true }).click();
    await expect(triggers.getByText(/L3 e R3 são o clique/)).toBeVisible();
    for (const [index, label] of ['L1', 'R1', 'L2', 'R2', 'L3', 'R3'].entries()) {
      const row = triggers.locator('.kb-row').nth(index);
      await expect(row.locator('span').first()).toHaveText(label);
      const key = row.getByRole('button');
      await key.focus(); await page.keyboard.press('Enter'); await page.keyboard.press(`Digit${index + 1}`);
      await expect(key).toHaveText(String(index + 1));
    }
    const l1 = triggers.getByRole('button', { name: /^L1:/ });
    await l1.click(); await page.keyboard.press('KeyW');
    await expect(l1).toHaveText('W');
    if (device === 'celular') await groups[3].getByRole('button', { name: titles[3], exact: true }).click();
    await expect(groups[3].getByRole('button', { name: /^Analógico esq. — frente:/ })).toHaveText('1');
    const mouse = groups[6];
    const during = groups[5];
    if (device === 'celular') {
      await mouse.getByRole('button', { name: 'Mouse (câmera)', exact: true }).click();
      await during.getByRole('button', { name: 'Durante a partida', exact: true }).click();
    }
    const sliders = mouse.getByRole('slider');
    expect(await mouse.evaluate(element => {
      const columns = [...element.querySelectorAll<HTMLElement>('[class*="mouseCol"]')];
      return columns.every(column => {
        const bounds = column.getBoundingClientRect();
        return [...column.children].every(child => {
          const box = child.getBoundingClientRect();
          return box.left >= bounds.left - 1 && box.right <= bounds.right + 1;
        });
      });
    })).toBe(true);
    await sliders.first().focus(); await page.keyboard.press('ArrowRight');
    await expect(sliders.first()).toHaveValue('1.1');
    await mouse.getByRole('combobox').selectOption('precisao');
    await sliders.nth(1).focus(); await page.keyboard.press('ArrowRight');
    const deadzone = await sliders.nth(1).inputValue();
    await mouse.getByRole('switch', { name: /Arraste até a borda/ }).check();
    await mouse.getByRole('switch', { name: /Mover o mouse/ }).uncheck();
    await expect(sliders.first()).toBeDisabled();
    await during.getByRole('switch').check();
    await expect(during).toContainText('F8'); await expect(during).toContainText('F9');
    await page.getByRole('button', { name: 'Salvar controles' }).click();
    await expect.poll(() => writes.length).toBe(1);
    const expectedKeys = { ...DEFAULT_KEYS, l1: 'KeyW', r1: 'Digit2', l2: 'Digit3', r2: 'Digit4', l3: 'Digit5', r3: 'Digit6', ls_up: 'Digit1' };
    expect(writes[0]).toMatchObject({ keys: expectedKeys, mouse_look: false, mouse_sensitivity: 1.1, show_stream_stats: true });
    await page.reload();
    await expect(page.getByRole('button', { name: 'Voltar ao padrão' })).toBeEnabled();
    if (device === 'celular') await mouse.getByRole('button', { name: 'Mouse (câmera)', exact: true }).click();
    await expect(mouse.getByRole('combobox')).toHaveValue('precisao');
    await expect(sliders.nth(1)).toHaveValue(deadzone);
    await expect(mouse.getByRole('switch', { name: /Arraste até a borda/ })).toBeChecked();
    await page.getByRole('button', { name: 'Voltar ao padrão' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Voltar ao padrão' }).click();
    await expect.poll(() => resets).toBe(1);
    await expect(page.getByRole('button', { name: 'Salvar controles' })).toBeDisabled();
    await expect(sliders.first()).toHaveValue('1');
    await expect(mouse.getByRole('switch', { name: /Mover o mouse/ })).toBeChecked();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}

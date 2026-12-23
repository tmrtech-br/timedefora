import { expect, test } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';
import expected from '../fixtures/mel0138-information.json';

for (const required of [true, false]) {
for (const registered of [true, false]) {
for (const [device, width, height] of [['desktop', 1440, 1000], ['tablet', 768, 1024], ['celular', 390, 844]] as const) {
  test(`MEL-0138 informações e consentimento — ${device} — proteção ${required} — registro ${registered}`, async ({ page }) => {
    assertNotProduction('mel0138');
    await page.setViewportSize({ width, height });
    const initiallyAllowed = required || registered;
    let allowed = initiallyAllowed;
    const afterOptout = initiallyAllowed ? [false] : [];
    const expectedPolicy = [...expected];
    if (!required) expectedPolicy[2] = 'A proteção de tela não é exigida: o vídeo pode ser transmitido sem proteção. Pessoas na fila poderão ver menus, avisos, notificações, chats e dados pessoais exibidos pelo jogo ou pelo console. Evite abrir telas sensíveis enquanto transmite.';
    let failSave = false;
    const writes: boolean[] = [];
    await page.addInitScript(() => sessionStorage.setItem('locaplay_network_test_v3', JSON.stringify({ savedAt: Date.now(), result: { status: 'good', mbps: 100, rttMs: 20, jitterMs: 2 } })));
    // Card 510: este teste é de outra parte da sala; o aviso "use um controle" fica dispensado.
    await page.addInitScript(() => localStorage.setItem('lp_controller_notice_v1', 'hidden'));
    await installMockApi(page, makeUserSession(), async ({ route, path: endpoint, method }) => {
      if (endpoint.endsWith('/spectator-preference') && method === 'GET') {
        await route.fulfill({ json: { broadcast_allowed: allowed, requires_screen_guard: required, consent_version: required ? '2:guard' : '2:unguarded', message: expectedPolicy[2] } }); return true;
      }
      if (endpoint.endsWith('/spectator-preference') && method === 'PUT') {
        if (failSave) { await route.fulfill({ status: 500, json: { detail: 'Falha simulada ao salvar' } }); return true; }
        allowed = route.request().postDataJSON().allowed;
        expect(route.request().postDataJSON().consent_version).toBe(required ? '2:guard' : '2:unguarded');
        writes.push(allowed);
        await route.fulfill({ json: { allowed } }); return true;
      }
      if (endpoint.endsWith('/waiting-room')) {
        await route.fulfill({ json: {
          id: 'mel0138', code: 'QA-0138', status: 'confirmed', mode: 'queue',
          starts_at: '2099-01-01T12:00:00Z', ends_at: '2099-01-01T13:00:00Z',
          minutes: 60, total_cents: 1000, discount_cents: 0, console_name: 'PS5 QA',
          game: { title: 'Jogo QA', slug: 'jogo-qa' }, allocation_policy: '', public_queue: [], can_join: false,
          spectator: { configured: true, enabled: false, state: 'unavailable', broadcast_allowed: allowed },
        } }); return true;
      }
      return false;
    });
    await page.goto('/sessoes/mel0138');
    const card = page.getByRole('region', { name: 'Modo Espectador' });
    await expect(card).toBeVisible();
    const output = path.resolve(__dirname, '../../../output');
    fs.mkdirSync(output, { recursive: true });
    if (process.env.MEL0138_CAPTURE_BEFORE === '1') {
      await card.screenshot({ path: path.join(output, `mel0138-antes-${device}.png`) });
      return;
    }
    const toggle = card.getByRole('switch');
    await expect(card.getByText(expectedPolicy[2], { exact: true })).toBeVisible();
    await expect(toggle).toBeChecked({ checked: initiallyAllowed });
    await expect(card.getByText('Somente o vídeo', { exact: false })).toHaveCount(0);
    await card.screenshot({ path: path.join(output, `mel0138-depois-${device}.png`) });
    const opener = card.getByRole('button', { name: 'Ler informações' });
    await opener.focus();
    await page.keyboard.press('Enter');
    const modal = page.getByRole('dialog', { name: 'Modo Espectador' });
    await expect(modal).toBeVisible();
    await expect(modal.getByRole('button')).toHaveCount(1);
    await expect(modal.getByRole('region', { name: 'Informações sobre o Modo Espectador' })).toBeFocused();
    const paragraphs = modal.locator('p');
    await expect(paragraphs).toHaveCount(4);
    expect(await paragraphs.allTextContents().then(items => items.map(item => item.replace(/\s+/g, ' ').trim()))).toEqual(expectedPolicy);
    await expect(paragraphs.first()).toHaveCSS('text-align', 'start');
    await page.keyboard.press('Tab');
    await expect(modal.getByRole('button', { name: 'Entendi!' })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(modal.getByRole('region')).toBeFocused();
    expect(await modal.evaluate(node => node.contains(document.activeElement))).toBe(true);
    await modal.screenshot({ path: path.join(output, `mel0138-modal-${device}.png`) });
    expect(await modal.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
    if (device === 'celular') {
      await page.setViewportSize({ width, height: 600 });
      const scrollRegion = modal.getByRole('region');
      expect(await scrollRegion.evaluate(node => node.scrollHeight > node.clientHeight)).toBe(true);
      await scrollRegion.focus();
      await page.keyboard.press('End');
      await expect.poll(() => scrollRegion.evaluate(node => node.scrollTop)).toBeGreaterThan(0);
      await expect(modal.getByRole('button', { name: 'Entendi!' })).toBeInViewport();
    }
    await modal.getByRole('button', { name: 'Entendi!' }).click();
    await expect(opener).toBeFocused();
    await expect(toggle).toBeChecked({ checked: initiallyAllowed });
    expect(writes).toEqual([]);
    if (initiallyAllowed) await toggle.uncheck();
    await expect(toggle).not.toBeChecked();
    expect(writes).toEqual(afterOptout);
    await opener.click();
    await expect(paragraphs).toHaveCount(4);
    await page.keyboard.press('Escape');
    await expect(modal).toHaveCount(0);
    await expect(opener).toBeFocused();
    await page.reload();
    await expect(toggle).not.toBeChecked();
    failSave = true;
    await toggle.click();
    if (!required) await modal.getByRole('button', { name: 'Li e autorizo a transmissão' }).click();
    await expect(card.getByRole('alert')).toBeVisible();
    await expect(toggle).not.toBeChecked();
    expect(writes).toEqual(afterOptout);
    failSave = false;
    await toggle.click();
    if (!required) {
      expect(writes).toEqual(afterOptout);
      await modal.getByRole('button', { name: 'Li e autorizo a transmissão' }).click();
    }
    await expect(toggle).toBeChecked();
    await expect.poll(() => writes).toEqual([...afterOptout, true]);
  });
}
}
}

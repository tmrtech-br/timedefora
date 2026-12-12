import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertCleanGeometry } from './helpers/layout';

test.describe('[MEL-253] Layout da fila de perfis em Admin/Aprovações', () => {
  test('alinhamento desktop/tablet, wrap mobile sem sobreposição/overflow, estados e texto longo sem espaços', async ({ page }) => {
    let mode: 'empty' | 'error' | 'long' = 'empty';
    let delayMs = 0;
    let consolesRequests = 0;

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), async ({ route, path, method }) => {
      if (path === '/api/admin/consoles' && method === 'GET') {
        consolesRequests += 1;
        if (delayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, delayMs));
        }
        if (mode === 'error') {
          await route.fulfill({ status: 500, json: { detail: 'Falha simulada' } });
          return true;
        }
        if (mode === 'empty') {
          await route.fulfill({ json: [] });
          return true;
        }
        await route.fulfill({
          json: [{ id: 'c-long', name: 'ConsoleSemEspaco'.repeat(4), code: 'CODIGOLONGO'.repeat(3), platform_code: 'PS5' }],
        });
        return true;
      }

      if (path === '/api/admin/consoles/c-long/profile' && method === 'GET') {
        await route.fulfill({
          json: {
            version: 2,
            requirement_enabled: true,
            profile: {
              id: 'prof-long',
              state: 'proposto',
              display_name: 'N'.repeat(80),
              psn_online_id: 'P'.repeat(80),
              warning_code: 'psn_online_id_mismatch',
              rejection_reason: 'M'.repeat(120),
              version: 2,
            },
          },
        });
        return true;
      }

      return false;
    });

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/admin/aprovacoes', { waitUntil: 'domcontentloaded' });

    const section = page.getByRole('region', { name: 'Fila de perfis do console' });
    const heading = section.getByRole('heading', { level: 2, name: 'Perfis para aprovação' });
    const reloadBtn = section.getByRole('button', { name: 'Recarregar fila de perfis' });

    await expect(section).toBeVisible();
    await expect(heading).toBeVisible();
    await expect(reloadBtn).toBeVisible();
    await expect(section.getByText('Carregue a fila para conferir as propostas de perfil.')).toBeVisible();

    // Não deve disparar load() automaticamente ao montar
    expect(consolesRequests).toBe(0);

    // Desktop (1366px) e Tablet (820px): título à esquerda e botão à direita na mesma linha
    for (const vp of [
      { name: 'Desktop 1366', width: 1366, height: 768 },
      { name: 'Tablet 820', width: 820, height: 1180 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const [sectionBox, headingBox, btnBox] = await Promise.all([
        section.boundingBox(),
        heading.boundingBox(),
        reloadBtn.boundingBox(),
      ]);
      expect(sectionBox).not.toBeNull();
      expect(headingBox).not.toBeNull();
      expect(btnBox).not.toBeNull();

      const headingMidY = headingBox!.y + headingBox!.height / 2;
      const btnMidY = btnBox!.y + btnBox!.height / 2;
      expect(Math.abs(headingMidY - btnMidY)).toBeLessThanOrEqual(4);
      expect(btnBox!.x).toBeGreaterThan(headingBox!.x + headingBox!.width);
      expect(sectionBox!.x + sectionBox!.width - (btnBox!.x + btnBox!.width)).toBeLessThanOrEqual(24);
      const audit = await assertCleanGeometry(page, `${vp.name} inicial`);
      expect(audit.cardOverflows).toEqual([]);
    }

    // Teclado e foco preservados + estado carregando sem duplicar chamada a load()
    await page.setViewportSize({ width: 1366, height: 768 });
    delayMs = 250;
    mode = 'empty';
    await reloadBtn.focus();
    await expect(reloadBtn).toBeFocused();
    await page.keyboard.press('Enter');

    await expect(reloadBtn).toBeDisabled();
    await expect(section.getByText('Carregando perfis…')).toBeVisible();
    await expect(section.getByText('Nenhum perfil aguardando aprovação.')).toBeVisible();
    await expect(reloadBtn).toBeEnabled();
    expect(consolesRequests).toBe(1);

    // Estado de erro
    delayMs = 0;
    mode = 'error';
    await reloadBtn.click();
    await expect(section.getByText('Não foi possível carregar a fila de perfis. Tente novamente.')).toBeVisible();
    expect(consolesRequests).toBe(2);

    // Estado populado com texto longo sem espaços em desktop, tablet e mobile
    mode = 'long';
    await reloadBtn.click();
    await expect(section.getByText('N'.repeat(80))).toBeVisible();
    await expect(section.getByText('P'.repeat(80))).toBeVisible();
    expect(consolesRequests).toBe(3);

    for (const vp of [
      { name: 'Desktop 1366', width: 1366, height: 768 },
      { name: 'Tablet 820', width: 820, height: 1180 },
      { name: 'Mobile 390', width: 390, height: 844 },
      { name: 'Mobile 360', width: 360, height: 800 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const audit = await assertCleanGeometry(page, `${vp.name} com texto longo`);
      expect(audit.cardOverflows).toEqual([]);
    }
  });
});

import { test, expect } from '@playwright/test';
import { readFileSync, mkdirSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import path from 'node:path';

const root = path.resolve(__dirname, '..');
const current = readFileSync(path.join(root, 'src/app/globals.css'), 'utf8');
const currentAdmin = readFileSync(path.join(root, 'src/app/admin.css'), 'utf8');
const baseline = process.env.CARD403_CAPTURES === '1' ? execFileSync('git', ['show', '912c649a:frontend/src/app/globals.css'], { cwd: root, encoding: 'utf8' }) : '';
const mobile = readFileSync(path.join(root, 'src/components/ResponsiveTable.module.css'), 'utf8').replace(/:global\(([^)]+)\)/g, '$1');
const beforeAdmin = process.env.CARD403_CAPTURES === '1' ? execFileSync('git', ['show', '912c649a:frontend/src/app/admin.css'], { cwd: root, encoding: 'utf8' }) : '';
const beforeMobile = process.env.CARD403_CAPTURES === '1' ? execFileSync('git', ['show', '912c649a:frontend/src/components/ResponsiveTable.module.css'], { cwd: root, encoding: 'utf8' }).replace(/:global\(([^)]+)\)/g, '$1') : '';

function fixture(css: string, admin: string, responsive: string, after: boolean) {
  return `<!doctype html><html lang="pt-BR"><head><style>${css}\n${admin}\n${responsive}\nbody { padding: 24px; background:#171126; color:#fff; } .example { max-width: 1050px; margin:auto; } .card { padding:18px; } .table-wrap { max-width:100%; } @media(max-width:700px){body{padding:12px}.card{padding:12px}}</style></head><body><main class="example"><h1>Consoles</h1><section class="card"><div class="table-wrap cards"><table class="table"><thead><tr><th>Console</th><th>Descrição</th><th>Ações</th></tr></thead><tbody>
  <tr><td data-label="Console">PS5 Sala 01</td><td data-label="Descrição">Console disponível para jogos e sessões compartilhadas. pseudonimosemespacosparavalidacaodotextomuitolongo</td><td class="actions">${after ? '<div class="dropdown-actions"><button class="btn sm dropdown-actions-trigger" aria-label="Ações de PS5 Sala 01"><span aria-hidden="true">•••</span></button></div>' : '<div class="dropdown-actions"><select class="btn sm dropdown-actions-select" aria-label="Ações de PS5 Sala 01"><option>Selecione uma ação</option><option>Ver</option><option>Editar</option></select></div>'}</td></tr>
  <tr><td data-label="Console">PS4 Sala 02</td><td data-label="Descrição"><span>Responsável<br><small>contato.muitolongo.exemplo.para.validar.rolagem.em.telas.pequenas@exemplo.test</small></span></td><td class="actions">${after ? '<div class="dropdown-actions"><button class="btn sm dropdown-actions-trigger" aria-label="Ações de PS4 Sala 02"><span aria-hidden="true">•••</span></button></div>' : '<div class="dropdown-actions"><select class="btn sm dropdown-actions-select"><option>Selecione uma ação</option></select></div>'}</td></tr>
  </tbody></table></div></section></main></body></html>`;
}

for (const viewport of [{ width: 1400, height: 900 }, { width: 390, height: 844 }, { width: 360, height: 800 }]) {
  test(`card 404: alinhamento e fluxo em ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    if (process.env.CARD403_CAPTURES === '1') {
      mkdirSync(path.join(root, 'docs/card403-404'), { recursive: true });
      await page.setContent(fixture(baseline, beforeAdmin, beforeMobile, false));
      await page.screenshot({ path: path.join(root, `docs/card403-404/antes-${viewport.width}.png`), fullPage: true });
    }
    await page.setContent(fixture(current, currentAdmin, mobile, true));
    const alignment = await page.locator('.table td').first().evaluate((element) => getComputedStyle(element).textAlign);
    expect(alignment).toBe(viewport.width <= 700 ? 'start' : 'justify');
    const dimensions = await page.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }));
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
    const wordRects = await page.locator('td[data-label="Descrição"]').first().evaluate((cell) => {
      const text = cell.firstChild!;
      const offset = text.textContent!.indexOf('compartilhadas');
      const range = document.createRange();
      range.setStart(text, offset); range.setEnd(text, offset + 'compartilhadas'.length);
      return range.getClientRects().length;
    });
    expect(wordRects).toBe(1);
    await expect(page.getByRole('button', { name: 'Ações de PS5 Sala 01' })).toBeVisible();
    if (process.env.CARD403_CAPTURES === '1') await page.screenshot({ path: path.join(root, `docs/card403-404/depois-${viewport.width}.png`), fullPage: true });
  });
}

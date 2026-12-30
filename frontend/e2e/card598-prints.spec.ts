import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const folder = path.resolve('../output/card598-prints');
const read = (file: string) => fs.readFileSync(path.resolve('../backend/migrations', file), 'utf8');
const ownerOriginal = read('124_documentos_juridicos_publicados.sql').split('$owner_v23$')[1];
const candidate = read('148_card598_termos_candidatos.sql');
const replacement = candidate.match(/'Para vendas realizadas após o aceite deste termo[^']*'/)?.[0].slice(1, -1) || '';
const ownerBody = ownerOriginal.replace(/O repasse é apurado após o encerramento[^\n]+/, replacement)
  .replace('{prazo_repasse_novo}', '7 dias após a aprovação do pagamento e somente depois de a sessão terminar sem incidente, com mínimo de 24 horas após a sessão');
const streamerBody = read('143_streamer_retencao_pix.sql').split('$streamer$')[1]
  .replace('## 1.', 'A parceria é exclusiva para pessoas com 18 anos ou mais.\n\n## 1.')
  .replace('{prazo_streamer}', 'Liberada 7 dias depois da aprovação do pagamento e somente depois de a sessão terminar sem incidente (mínimo de 24 horas após a sessão). Pelo Stripe, o envio é no repasse semanal de segunda-feira, 10h, horário de Brasília.\n\nEste prazo se aplica a novas vendas após o aceite deste termo. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores não modificam vendas já realizadas.');
const notice = 'O prazo proposto foi alterado de 7 para 10 dias. A aplicação a novas vendas depende da publicação e do aceite do termo correspondente; vendas anteriores mantêm o prazo registrado.';

test('capturas locais: parâmetros, minutas de termos e aviso', async ({ page }) => {
  test.setTimeout(180000);
  assertNotProduction('card598-previews');
  fs.mkdirSync(folder, { recursive: true });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path: api }) => {
    if (api === '/api/admin/settings') { await route.fulfill({ json: { values: { payout_delay_days: 7 }, defaults: {}, critical: ['payout_delay_days'] } }); return true; }
    if (api === '/api/admin/platforms' || api === '/api/admin/consoles') { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: /^Pagamentos e recebimentos/ }).click();
  const param = page.locator('fieldset').filter({ hasText: 'Prazo dos repasses' });
  await expect(param).toBeVisible();
  await param.screenshot({ path: path.join(folder, 'parametro.png') });
  await page.unrouteAll({ behavior: 'wait' });
  await installMockApi(page, makeUserSession(['client', 'owner']), async ({ route, path: api }) => {
    if (api === '/api/owner/program-terms') { await route.fulfill({ json: { id:'previa', version:'2.4', title:'Termos do Proprietário — prévia local', body:ownerBody, published_at:'2000-01-01T00:00:00Z', accepted_at:null, is_owner:true, previously_accepted:true, text_hash:'a'.repeat(64) } }); return true; }
    if (api === '/api/me/notifications') { await route.fulfill({ json: [{ id:'previa', title:'Prazo dos repasses atualizado', body:notice, link:'/proprietario/termos', read_at:null, created_at:'2000-01-01T00:00:00Z' }] }); return true; }
    return false;
  });
  await page.goto('/proprietario/termos');
  const owner = page.locator('li.enroll-item').filter({ has: page.getByRole('heading', { name:'Repasse', exact:true }) });
  await expect(owner).toBeVisible();
  await owner.screenshot({ path: path.join(folder, 'termo-proprietario.png') });
  await page.goto('/notificacoes');
  const card = page.locator('article').filter({ hasText:'Prazo dos repasses atualizado' });
  await expect(card).toBeVisible();
  await card.locator('time').evaluate(el => el.textContent = 'Data simulada');
  await card.screenshot({ path: path.join(folder, 'aviso.png') });
  await page.unrouteAll({ behavior: 'wait' });
  await installMockApi(page, makeUserSession(['client'], { is_streamer:true }), async ({ route, path: api }) => {
    if (api === '/api/streamer/access') { await route.fulfill({ json: { linked:true, name:'Streamer de teste', status:'active', owner_authorized:false, is_owner:false, terms:{ id:'previa', version:'1.5', title:'Termos do streamer — prévia local', body:streamerBody, accepted_at:null, text_hash:'b'.repeat(64) } } }); return true; }
    return false;
  });
  await page.goto('/streamer');
  const streamer = page.locator('li.enroll-item').filter({ has: page.getByRole('heading', { name:'Prazo de liberação', exact:true }) });
  await expect(streamer).toBeVisible();
  await streamer.screenshot({ path: path.join(folder, 'termo-streamer.png') });
});

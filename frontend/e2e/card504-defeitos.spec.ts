import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';
import { continueOwnerRegistration } from './helpers/ownerActions';

/** Card 504: defeitos e fluxo do cadastro da conta e do console do proprietário, com o servidor simulado. */
const CONSOLE = '11111111-1111-1111-1111-111111111111';
const ACCOUNT = '22222222-2222-2222-2222-222222222222';

type Options = {
  app?: 'incomplete' | 'active';
  setup?: Partial<Record<'connection' | 'psn' | 'games' | 'price' | 'availability', boolean>>;
  review?: Record<string, unknown>;
  draftStep?: number;
};

async function mock(page: Page, opts: Options = {}) {
  const posted: { path: string; body: Record<string, unknown> }[] = [];
  const app = opts.app ?? 'active';
  const done = app === 'active';
  const approved = opts.review?.status === 'approved';
  const record = { id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste', platform_code: 'PS5', status: 'unconfigured', is_published: false,
    review_status: approved ? 'approved' : 'draft', approved_at: approved ? '2026-12-01T00:00:00Z' : null, pending: {}, agent_id: 'ag',
    agent_state: 'assigned', psn_account_id: ACCOUNT };
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api/, '');
    const reply = (json: unknown) => route.fulfill({ json });
    if (req.method() === 'POST') posted.push({ path, body: (req.postDataJSON() ?? {}) as Record<string, unknown> });
    if (path === '/maintenance') return reply({ state: 'off' });
    if (path === '/features') return reply({ ps5_psn_enabled: true, psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/me/session') return reply({ authenticated: true, user: { id: 'o', username: 'dono', full_name: 'Dono Teste',
      email: 'dono@example.test', email_verified: true, roles: ['owner'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false } });
    if (path === '/owner/program-terms') return reply({ id: 't', version: '1', title: 'Termos', body: 'Termos', accepted_at: '2026-11-01T00:00:00Z', is_owner: true, is_staff: false });
    if (path === '/owner/consoles') return reply([record]);
    if (path === '/owner/psn-accounts') return reply([{ id: ACCOUNT, label: 'Conta Teste', online_id: 'Online', status: 'linked', sony_tested: true,
      agent_id: 'ag', app_link_status: app, ps5_queried: done }]);
    if (path === `/owner/consoles/${CONSOLE}/review`) return reply({ status: 'draft', missing: [], pending: {}, pending_windows: [],
      setup: { connection: false, psn: done, games: false, price: false, availability: false, ...opts.setup },
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: done, ps5_queried: done, can_continue: done }, ...opts.review });
    if (path === `/owner/consoles/${CONSOLE}/profile`) return reply({ profile: null, version: 0, requirement_enabled: false, deadline: null, expired_at: null });
    if (path === `/owner/consoles/${CONSOLE}/connection-settings`) return reply({ current: null, pending: null });
    if (path === `/owner/consoles/${CONSOLE}/games`) return reply({ games: [], assignments: [], drafts: [{ id: 'g1', title: 'Meu jogo', status: 'draft' }],
      inventory: { result: 'success', psn_account_id: ACCOUNT, captured_at: new Date().toISOString(), expires_at: new Date(Date.now() + 300_000).toISOString(),
        games: [], pending: [{ code: 'PPSA01234_00', reason: 'unknown', name: 'Astro Bot' }] } });
    if (path === '/owner/games/title-metadata') {
      const title = new URL(req.url()).searchParams.get('title');
      if (title === 'Jogo de Corrida') return reply({ found: true, source: 'igdb', title, external_id: '2', description: 'Corrida de carros.', genres: ['Corrida'] });
      if (title !== 'Astro Bot') return reply({ found: false });
      return reply({ found: true, source: 'igdb', title: 'Astro Bot', external_id: '1',
        short_description: 'Aventura espacial', description: 'Um robozinho no espaço.', cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg',
        genres: ['Plataforma'], age_rating: 'L', release_date: '2024-09-06' });
    }
    if (path === `/owner/consoles/${CONSOLE}/launch-scripts`) return reply({ console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' }, games: [], agent_ready: true, buttons: [], psn_online_id: null });
    if (path === '/games/title-suggestions') return reply({ titles: [], total: 0, has_more: false });
    return reply([]);
  });
  if (opts.draftStep !== undefined) await page.addInitScript(({ step, id }) => {
    window.localStorage.setItem('lp-owner-registration:o', JSON.stringify({ [id]: { version: 2, accountFirst: true, step, furthest: 6, fields: {} } }));
  }, { step: opts.draftStep, id: CONSOLE });
  return posted;
}

async function open(page: Page) {
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
}
const tab = (page: Page, name: string) => page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name });

test('cadastro: Cadastrar só com os termos obrigatórios e volta a desabilitar ao desmarcar', async ({ page }) => {
  await installMockApi(page, { authenticated: false });
  await page.goto('/cadastrar');
  const submit = page.getByRole('button', { name: 'Cadastrar', exact: true });
  await page.getByRole('textbox', { name: 'Senha', exact: true }).fill('Senha-forte-123!');
  await page.getByRole('textbox', { name: 'Confirmar senha' }).fill('Senha-forte-123!');
  await expect(submit).toBeDisabled();
  const required = [/18 anos ou mais/, /termos de uso/, /política de privacidade/];
  for (const name of required) await page.getByRole('switch', { name }).check();
  await expect(submit).toBeEnabled();
  for (const name of required) {
    await page.getByRole('switch', { name }).uncheck();
    await expect(submit).toBeDisabled();
    await page.getByRole('switch', { name }).check();
  }
});

test('Sugerir jogo traz os dados do jogo e envia junto', async ({ page }) => {
  const posted = await mock(page, { setup: { connection: true, psn: true } });
  await open(page);
  await page.getByRole('button', { name: 'Sugerir jogo' }).click();
  const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
  await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
  await expect(dialog.getByLabel('Capa', { exact: false })).toHaveValue('https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg');
  await dialog.getByRole('button', { name: 'Sugerir jogo' }).click();
  await expect.poll(() => posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toMatchObject({
    title: 'Astro Bot', installed_code: 'PPSA01234_00', cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg',
    description: 'Um robozinho no espaço.', genres: ['Plataforma'], age_rating: 'L' });
});

// O nome digitado à mão não pode levar os dados do jogo que estava antes na tela.
for (const [title, expected] of [
  ['Outro Jogo Qualquer', {}],
  ['Jogo de Corrida', { description: 'Corrida de carros.', genres: ['Corrida'] }],
] as const) {
  test(`Sugerir jogo com o nome digitado "${title}" envia só os dados desse nome`, async ({ page }) => {
    const posted = await mock(page, { setup: { connection: true, psn: true } });
    await open(page);
    await page.getByRole('button', { name: 'Sugerir jogo' }).click();
    const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
    await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
    await dialog.getByRole('combobox', { name: /Nome do jogo/ }).fill(title);
    await dialog.getByRole('button', { name: 'Sugerir jogo' }).click();
    await expect.poll(() => posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toBeTruthy();
    expect(posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toEqual({ ...expected, title, cover_url: null, installed_code: 'PPSA01234_00' });
  });
}

test('configuração de uso: cartões e aba Conexão só liberam depois do vínculo concluído', async ({ page }) => {
  await mock(page, { app: 'incomplete' });
  await open(page);
  await expect(page.getByLabel('Conta PSN que o console vai usar')).toBeDisabled();
  await expect(page.getByRole('region', { name: 'Perfil do console', exact: true }).getByRole('button', { name: 'Recarregar perfil' })).toBeDisabled();
  await expect(tab(page, 'Conexão e transmissão')).toBeDisabled();
});

test('configuração de uso concluída libera os cartões e a aba Conexão', async ({ page }) => {
  await mock(page, { draftStep: 1 });
  await open(page);
  await expect(page.getByLabel('Conta PSN que o console vai usar')).toBeEnabled();
  await expect(page.getByRole('region', { name: 'Perfil do console', exact: true }).getByRole('button', { name: 'Cadastrar perfil' })).toBeEnabled();
  await expect(tab(page, 'Conexão e transmissão')).toBeEnabled();
});

for (const [name, detections, enabled] of [
  ['sem jogo reconhecido fica desabilitado', { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 }, false],
  ['com o jogo reconhecido habilita', { missing: 0, submitted: 0, unsent: 1, approved: 0, total: 1 }, true],
] as const) {
  test(`Enviar reconhecimento para aprovação ${name}`, async ({ page }) => {
    await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, tests_validated: true, detections } });
    await open(page);
    await tab(page, 'Detectar jogo').click();
    const send = page.getByRole('button', { name: 'Enviar reconhecimento para aprovação' });
    await expect(send).toBeVisible();
    await expect(send).toBeEnabled({ enabled });
  });
}

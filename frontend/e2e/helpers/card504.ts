import type { Page } from '@playwright/test';
import { continueOwnerRegistration } from './ownerActions';

/** Card 504: defeitos e fluxo do cadastro da conta e do console do proprietário, com o servidor simulado. */
export const CONSOLE = '11111111-1111-1111-1111-111111111111';
export const ACCOUNT = '22222222-2222-2222-2222-222222222222';

export type Options = {
  app?: 'incomplete' | 'active';
  setup?: Partial<Record<'connection' | 'psn' | 'games' | 'price' | 'availability', boolean>>;
  review?: Record<string, unknown>;
  draftStep?: number;
  /** Destino de repasse do proprietário: Pix (padrão) ou nenhum. */
  pix?: boolean;
  /** Exigência de perfil ligada no console (o card do perfil só aparece assim, card 525). */
  profileRequired?: boolean;
};

export async function mock(page: Page, opts: Options = {}) {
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
      email: 'dono@example.test', has_password: true, email_verified: true, roles: ['owner'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false } });
    if (path === '/owner/program-terms') return reply({ id: 't', version: '1', title: 'Termos', body: 'Termos', accepted_at: '2026-11-01T00:00:00Z', is_owner: true, is_staff: false });
    if (path === '/owner/consoles') return reply([record]);
    if (path === '/owner/payout-destination') return reply(opts.pix === false ? null : { kind: 'pix', masked: '***99', updated_at: '2026-12-01T00:00:00Z' });
    if (path === '/owner/psn-accounts') return reply([{ id: ACCOUNT, label: 'Conta Teste', online_id: 'Online', status: 'linked', sony_tested: true,
      agent_id: 'ag', app_link_status: app, ps5_queried: done }]);
    if (path === `/owner/consoles/${CONSOLE}/review`) return reply({ status: 'draft', missing: [], pending: {}, pending_windows: [],
      setup: { connection: false, psn: done, games: false, price: false, availability: false, ...opts.setup },
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: done, ps5_queried: done, can_continue: done }, ...opts.review });
    if (path === `/owner/consoles/${CONSOLE}/profile`) return reply({ profile: null, version: 0, requirement_enabled: opts.profileRequired ?? false, deadline: null, expired_at: null });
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
    if (path === `/owner/consoles/${CONSOLE}/availability`) return reply(null);
    if (path === '/games/title-suggestions') return reply({ titles: [], total: 0, has_more: false });
    return reply([]);
  });
  if (opts.draftStep !== undefined) await page.addInitScript(({ step, id }) => {
    window.localStorage.setItem('lp-owner-registration:o', JSON.stringify({ [id]: { version: 2, accountFirst: true, step, furthest: 6, fields: {} } }));
  }, { step: opts.draftStep, id: CONSOLE });
  return posted;
}

export async function open(page: Page) {
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
}
export const tab = (page: Page, name: string) => page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name });

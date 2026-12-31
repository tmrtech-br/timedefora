'use client';
import DateFilter from '@/components/DateFilter';
import { exportExcel } from './exportReport';
import { useEffect, useState } from 'react';
import { Copy, ShieldCheck, ShieldPlus } from 'lucide-react';
import { Alert, Field, Modal, Switch } from '@/components/ui';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useReveal } from '@/lib/useScrollTo';
import TicketStatus from './TicketStatus';
import AdminTicket from './AdminTicket';
import AdminHeader, { ExportButtons } from './AdminHeader';
import { downloadReportPdf } from '@/lib/reportPdf';
import { toast } from '@/components/Toaster';
import { ApiError, del, get, post, put } from '@/lib/api';
import ImpedimentList, { type Impediment } from '@/components/ImpedimentList';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { BusyButton } from '@/components/busy/Busy';
import { PAGE_SIZE, usePaged } from '@/lib/usePaged';
import { dateTime, DATA_REQUEST_STATUS, TICKET_CATEGORY } from '@/lib/format';
import { permissionLabel } from '@/lib/permissionsLabels';
import { auditAction, auditChanges, auditTable, AUDIT_TABLES, CHANNEL_LABEL, DELIVERY_STATUS, eventLabel } from '@/lib/adminLabels';
import { DataTable, DropdownActions, FIELD_LABELS, FilterBar, Pager, useAction, useAsk, useConfirm } from './common';
const DR_STATUS_PT = { in_progress: 'Em andamento', completed: 'Concluir', rejected: 'Recusar' } as const;

type R = Record<string, unknown>;

type CatalogItem = { key: string; label: string; kind: 'menu' | 'level' | 'action'; minimum: string };
type PermissionDocument = {
  version: number;
  overrides: Record<string, boolean>;
  profile_id?: string | null;
  profiles?: { id: string; name: string; role_code: string | null }[];
  catalog: CatalogItem[];
};
type Profile = { id: string; name: string; description: string; role_code: string | null; overrides: Record<string, boolean>; version: number; users: number };
const ROLE_RANK: Record<string, number> = { operator: 1, admin: 2, superadmin: 3 };

/** Perfis de permissão: conjuntos de telas liberadas. Perfis de papel valem para todos daquele papel. */
function PermissionProfiles() {
  const list = useApi<{ profiles: Profile[]; catalog: CatalogItem[] }>('/admin/permission-profiles');
  const { run, msg, busy } = useAction();
  const [ask, askDialog] = useAsk();
  const [confirmRole, roleConfirmDialog] = useConfirm();
  const [sending, setSending] = useState('');   // id do perfil em exclusão
  const [editing, setEditing] = useState<{ id?: string; role_code: string | null; name: string; description: string; overrides: Record<string, boolean>; version?: number } | null>(null);
  const menus = list.data?.catalog.filter((c) => c.kind === 'menu') ?? [];
  // Conta só as telas que o papel do perfil alcança (perfis personalizados: até o papel do usuário, contado sem limite).
  const visibleCount = (o: Record<string, boolean>, role: string | null) =>
    menus.filter((m) => o[m.key] !== false && (!role || ROLE_RANK[m.minimum] <= ROLE_RANK[role])).length;
  return <section className="card stack">
    <div className="spread"><div><h2 style={{ margin: 0 }}>Perfis de permissão</h2>
      <p className="small muted" style={{ margin: '4px 0 0' }}>Escolha quais telas cada perfil pode ver. Os perfis de papel valem para todos com aquele papel; perfis personalizados são atribuídos em “Permissões” de cada usuário. O papel continua limitando o acesso.</p></div>
      <button className="btn primary" onClick={() => setEditing({ role_code: null, name: '', description: '', overrides: {} })}><ShieldPlus size={16} aria-hidden />Novo perfil</button></div>
    {msg}{askDialog}
    {list.error && <Alert inline kind="error">{list.error.message}</Alert>}
    {!list.data && !list.error && <div className="skeleton" style={{ height: 120 }} />}
    {list.data && <div className="perm-profiles">{list.data.profiles.map((pr, i) => <article key={pr.id} className="perm-profile" style={{ '--i': i } as React.CSSProperties}>
      <header><ShieldCheck size={18} aria-hidden style={{ color: '#c790fc' }} /><h3>{pr.name}</h3>
        <span className="pill" style={{ marginLeft: 'auto' }}>{pr.role_code ? 'Papel' : `${pr.users} usuário(s)`}</span></header>
      <p>{pr.description || 'Sem descrição.'}</p>
      <meter min={0} max={Math.max(1, menus.length)} value={visibleCount(pr.overrides, pr.role_code)} aria-label="Telas liberadas" />
      <p className="small">{visibleCount(pr.overrides, pr.role_code)} de {menus.length} telas liberadas</p>
      <div className="row">
        <button className="btn sm" onClick={() => setEditing({ id: pr.id, role_code: pr.role_code, name: pr.name, description: pr.description, overrides: pr.overrides, version: pr.version })}>Editar</button>
        {!pr.role_code && <BusyButton compact busy={sending === pr.id} busyLabel="Excluindo…" className="btn sm danger" disabled={busy} onClick={async () => {
          const reason = await ask({ title: `Excluir o perfil ${pr.name}?`, label: 'Motivo da exclusão', danger: true, confirm: 'Excluir',
            message: 'Os usuários com este perfil voltam a seguir apenas o perfil do papel.' });
          if (reason) void run(async () => {
            setSending(pr.id);
            try { await del(`/admin/permission-profiles/${pr.id}`, { reason }); await list.reload(); } finally { setSending(''); }
          }, 'Perfil excluído.');
        }}>Excluir</BusyButton>}
      </div>
    </article>)}</div>}
    {editing && <Modal title={editing.id ? `Editar perfil ${editing.name}` : 'Novo perfil de permissão'} onClose={() => setEditing(null)}>
      <form className="stack" onSubmit={(e) => {
        e.preventDefault();
        void run(async () => {
          const body = { name: editing.name, description: editing.description, overrides: editing.overrides, version: editing.version };
          if (editing.id) await put(`/admin/permission-profiles/${editing.id}`, body);
          else await post('/admin/permission-profiles', body);
          setEditing(null); await list.reload();
        }, editing.id ? 'Perfil atualizado.' : 'Perfil criado.');
      }}>
        <div className="grid2">
          <Field label="Nome do perfil" required><input minLength={2} maxLength={60} disabled={!!editing.role_code} value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} /></Field>
          <Field label="Descrição"><input maxLength={300} value={editing.description} onChange={(e) => setEditing({ ...editing, description: e.target.value })} /></Field>
        </div>
        <div className="spread"><b>Telas que este perfil pode ver</b><div className="row">
          <button type="button" className="btn sm" onClick={() => setEditing({ ...editing, overrides: Object.fromEntries(Object.entries(editing.overrides).filter(([k]) => !k.startsWith('menu:'))) })}>Marcar todas</button>
          <button type="button" className="btn sm" onClick={() => setEditing({ ...editing, overrides: { ...editing.overrides, ...Object.fromEntries(menus
            .filter((m) => !(editing.role_code === 'superadmin' && m.key === 'menu:usuarios')).map((m) => [m.key, false])) } })}>Desmarcar todas</button></div></div>
        <div className="perm-scroll"><div className="perm-menu-grid">{menus.map((m) => {
          const on = editing.overrides[m.key] !== false;
          const aboveRole = editing.role_code ? ROLE_RANK[m.minimum] > ROLE_RANK[editing.role_code] : false;
          const locked = editing.role_code === 'superadmin' && m.key === 'menu:usuarios';
          return <div key={m.key} className={`perm-menu-item${on && !aboveRole ? '' : ' off'}`}>
            <span>{m.label}<small>{aboveRole ? `Exige ${ROLE_NAMES[m.minimum]}` : `A partir de ${ROLE_NAMES[m.minimum] ?? m.minimum}`}</small></span>
            <Switch label={<span className="sr-only">{m.label}</span>} checked={on && !aboveRole} disabled={aboveRole || locked} onChange={(checked) => setEditing((cur) => {
              if (!cur) return cur;
              const overrides = { ...cur.overrides };
              if (checked) delete overrides[m.key]; else overrides[m.key] = false;
              return { ...cur, overrides };
            })} />
          </div>;
        })}</div></div>
        <div className="row"><BusyButton className="btn primary" type="submit" busy={busy} busyLabel="Salvando…" disabled={busy || editing.name.trim().length < 2}>{editing.id ? 'Salvar perfil' : 'Criar perfil'}</BusyButton>
          <button className="btn" type="button" onClick={() => setEditing(null)}>Cancelar</button></div>
      </form>
    </Modal>}
  </section>;
}

const ROLE_NAMES: Record<string, string> = {
  client: 'Cliente', operator: 'Operador', admin: 'Administrador', superadmin: 'Superadministrador', owner: 'Proprietário',
};
const MANAGEABLE_ROLES = new Set(['operator', 'admin', 'superadmin', 'owner']);

export function parseRoleSelection(raw: string): { grant: boolean; role: string } | null {
  const [prefix, role] = raw.split(':');
  if ((prefix !== '+' && prefix !== '-') || !role || !MANAGEABLE_ROLES.has(role)) return null;
  return { grant: prefix === '+', role };
}

export function roleChangeConfirmOptions(username: string, role: string, grant: boolean) {
  const roleName = ROLE_NAMES[role] ?? role;
  return {
    title: `${grant ? 'Conceder' : 'Remover'} papel ${roleName}?`,
    confirm: grant ? 'Confirmar concessão' : 'Confirmar remoção',
    danger: !grant || role === 'superadmin',
    message: grant
      ? role === 'superadmin'
        ? <>Confirma conceder o papel <b>{roleName}</b> para <b>{username}</b>? Este papel concede acesso administrativo total ao sistema.</>
        : <>Confirma conceder o papel <b>{roleName}</b> para <b>{username}</b>? As permissões da conta serão atualizadas imediatamente.</>
      : <>Confirma remover o papel <b>{roleName}</b> de <b>{username}</b>? As permissões associadas deixarão de valer imediatamente.</>,
  };
}

export async function executeConfirmedRoleChange({
  raw,
  userId,
  username,
  confirm,
  apply,
}: {
  raw: string;
  userId: string;
  username: string;
  confirm: (options: ReturnType<typeof roleChangeConfirmOptions>) => Promise<boolean>;
  apply: (payload: { userId: string; role: string; grant: boolean }) => Promise<unknown>;
}): Promise<boolean> {
  const parsed = parseRoleSelection(raw);
  if (!parsed) return false;
  const approved = await confirm(roleChangeConfirmOptions(username, parsed.role, parsed.grant));
  if (!approved) return false;
  await apply({ userId, role: parsed.role, grant: parsed.grant });
  return true;
}
const USER_STATUS: Record<string, string> = {
  active: 'Ativo', pending_verification: 'Aguardando verificação', suspended: 'Suspenso', deleted: 'Excluído',
};
const TICKET_PRIORITY: Record<string, string> = { low: 'Baixa', normal: 'Normal', high: 'Alta', urgent: 'Urgente' };
const PRIORITY_TONE: Record<string, string> = { high: 'amber', urgent: 'red' };
const DATA_REQUEST_TYPE: Record<string, string> = {
  access: 'Acesso aos dados', rectification: 'Correção de dados', deletion: 'Exclusão da conta',
  portability: 'Portabilidade', consent_revocation: 'Revogação de consentimento',
};

const USERS_PAGE = 5;
const USER_FILTERS = { q: '', role: '', status: '', date_from: '', date_to: '' };

/** Data vazia fica fora do endereço: a API recusa `date_from=`. */
const withoutEmptyDates = (filters: Record<string, string>) =>
  new URLSearchParams(Object.entries(filters).filter(([key, value]) => value || !key.startsWith('date_')));

export function Users() {
  const [filters, setFilters] = useState(USER_FILTERS);
  const [draft, setDraft] = useState(filters);
  const { me } = useAuth();
  const list = usePaged<R>(`/admin/users?${withoutEmptyDates(filters)}`, 100, 0, USERS_PAGE);
  // "Filtrar" gira só na consulta que ele pediu, não na troca de página.
  const [filtering, setFiltering] = useState(false);
  if (filtering && !list.loading) setFiltering(false);
  const { run, msg, busy } = useAction();
  const [ask, askDialog] = useAsk();
  const [confirmRole, roleConfirmDialog] = useConfirm();
  const sup = me?.roles.includes('superadmin');
  const isAdmin = Boolean(me?.roles.includes('admin') || sup);
  const [permissions, setPermissions] = useState<PermissionDocument & { userId: string; username: string }>();
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [blocked, setBlocked] = useState<{ username: string; impediments: Impediment[] }>();
  const runForUser = (userId: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusyUserId(userId);
    return run(fn, ok).finally(() => setBusyUserId((current) => (current === userId ? null : current)));
  };
  const toggleSuspension = async (r: R) => {
    const susp = r.status !== 'suspended';
    const reason = await ask({ title: `${susp ? 'Suspender' : 'Reativar'} ${String(r.username)}?`, label: susp ? 'Motivo da suspensão' : 'Motivo da reativação',
      danger: susp, confirm: susp ? 'Suspender' : 'Reativar', message: susp ? 'A pessoa perde o acesso e as sessões abertas são encerradas.' : undefined });
    if (reason) void runForUser(String(r.id), async () => { await post(`/admin/users/${r.id}/suspension`, { suspend: susp, reason }); await list.reload(); }, 'Atualizado.');
  };
  const toggleBooking = async (r: R) => {
    const block = !r.booking_blocked_at;
    const reason = await ask({ title: `${block ? 'Pausar' : 'Liberar'} novas reservas de ${String(r.username)}?`,
      label: block ? 'Motivo da pausa' : 'Motivo da liberação', danger: block, confirm: block ? 'Pausar reservas' : 'Liberar reservas',
      message: block ? 'A pessoa não consegue fazer novas reservas até a equipe liberar. Reservas e sessões atuais não mudam.'
        : 'A pessoa volta a poder reservar normalmente.' });
    if (reason) void runForUser(String(r.id), async () => { await post(`/admin/users/${r.id}/booking-block`, { blocked: block, reason }); await list.reload(); }, block ? 'Reservas pausadas.' : 'Reservas liberadas.');
  };
  const openPermissions = (r: R) => {
    const userId = String(r.id);
    return runForUser(userId, async () => {
      const data = await get<PermissionDocument>(`/admin/users/${userId}/permissions`);
      setPermissions({ ...data, userId, username: String(r.username) });
    });
  };
  const removeUser = async (r: R) => {
    const consoles = (r.owned_consoles as string[] | undefined) ?? [];
    const reason = await ask({ title: `Excluir ${String(r.username)}?`, label: 'Motivo da exclusão',
      message: <>A conta perde o acesso e o histórico operacional é preservado.
        {consoles.length > 0 && <p><b>Serão retirados do ar e excluídos: {consoles.length} {consoles.length === 1 ? 'console' : 'consoles'}</b> ({consoles.join(', ')}).</p>}</>,
      danger: true, confirm: 'Excluir' });
    if (!reason) return;
    void runForUser(String(r.id), async () => {
      try { await del(`/admin/users/${r.id}`, { reason }); }
      catch (e) {
        if (e instanceof ApiError && e.code === 'user_in_use') setBlocked({ username: String(r.username), impediments: e.data.impediments as Impediment[] });
        throw e;
      }
      await list.reload();
    }, 'Usuário excluído.');
  };
  const changeRole = async (r: R, raw: string) => {
    await executeConfirmedRoleChange({
      raw,
      userId: String(r.id),
      username: String(r.username),
      confirm: confirmRole,
      apply: ({ userId, role, grant }) => runForUser(
        userId,
        async () => { await post(`/admin/users/${userId}/roles`, { role, grant }); await list.reload(); },
        'Papéis atualizados.',
      ),
    });
  };
  return (
    <div className="stack">
      <AdminHeader eyebrow="Sistema" title="Usuários e permissões" subtitle="Senhas, tokens e dados sensíveis nunca são exibidos." />
      {msg}
      <form className="card stack audit-filters" onSubmit={(e) => {
        e.preventDefault();
        if (String(withoutEmptyDates(filters)) !== String(withoutEmptyDates(draft))) list.setData(null);
        setFiltering(true);
        setFilters(draft);
      }}>
        <div className="audit-filter-grid">
          <Field label="Buscar usuário"><input type="search" placeholder="Usuário, e-mail ou nome" value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} /></Field>
          <Field label="Papel"><select value={draft.role} onChange={(e) => setDraft({ ...draft, role: e.target.value })}>
            <option value="">Todos</option>{Object.entries(ROLE_NAMES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></Field>
          <Field label="Status"><select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
            <option value="">Todos</option>{Object.entries(USER_STATUS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></Field>
          <DateFilter label="Cadastro a partir de" value={draft.date_from} max={draft.date_to || undefined} onChange={(date_from) => setDraft({ ...draft, date_from })} />
          <DateFilter label="Cadastro até" value={draft.date_to} min={draft.date_from || undefined} onChange={(date_to) => setDraft({ ...draft, date_to })} />
        </div>
        <div className="row"><BusyButton compact type="submit" className="btn primary" busy={filtering && list.loading} busyLabel="Filtrando…">Filtrar</BusyButton><button type="button" className="btn" onClick={() => {
          if (Object.values(filters).some(Boolean)) list.setData(null);
          setDraft(USER_FILTERS); setFilters(USER_FILTERS);
        }}>Limpar filtros</button></div>
      </form>
      <section className="card users-grid"><DataTable limit={USERS_PAGE} rows={list.rows} error={list.error?.message} cols={[['Usuário', (r) => <div><b>{String(r.username)}</b><div className="small muted">{String(r.full_name)}</div><div className="small muted users-email">{String(r.email)}</div></div>],
        ['Papéis', (r) => <div>{(r.roles as string[]).map((role) => ROLE_NAMES[role] ?? role).join(', ')}
          {Boolean(r.owner_interest_at) && !(r.roles as string[]).includes('owner') && <div><span className="pill amber" title={`Desde ${dateTime(String(r.owner_interest_at))}`}>Quer alugar console</span></div>}</div>], ['Status', (r) => <div>{USER_STATUS[String(r.status)] ?? 'Indefinido'}
          {Boolean(r.booking_blocked_at) && <div><span className="pill amber" title={`${String(r.booking_block_reason ?? '')} · desde ${dateTime(String(r.booking_blocked_at))}`}>Reservas pausadas</span></div>}</div>], ['Último acesso', (r) => dateTime(r.last_login_at as string)],
        ['Ações', (r) => <div className="user-actions">
          <DropdownActions label={`Ações de ${String(r.username)}`} disabled={busy} loading={busy && busyUserId === String(r.id)} actions={[
            { id: 'suspend', label: r.status === 'suspended' ? 'Reativar' : 'Suspender', execute: () => { void toggleSuspension(r); } },
            ...(isAdmin ? [{ id: 'booking', label: r.booking_blocked_at ? 'Liberar reservas' : 'Pausar reservas', execute: () => { void toggleBooking(r); } }] : []),
            ...(sup && r.id !== me?.id ? [{ id: 'permissions', label: 'Permissões', execute: () => openPermissions(r) }] : []),
            ...(sup ? ['operator', 'admin', 'superadmin', 'owner'].map((x) => {
              const hasRole = (r.roles as string[]).includes(x);
              return { id: `role-${x}`, label: `${hasRole ? 'Remover' : 'Conceder'} ${ROLE_NAMES[x] ?? x}`, execute: () => changeRole(r, `${hasRole ? '-' : '+'}:${x}`) };
            }) : []),
            ...(sup && r.id !== me?.id && me?.permission_overrides?.['action:DELETE:/admin/users/{uid}'] !== false
              ? [{ id: 'delete', label: 'Excluir', danger: true, execute: () => { void removeUser(r); } }] : []),
          ]} /></div>]]} /><Pager list={list} /></section>
      {sup && <PermissionProfiles />}
      {askDialog}
      {roleConfirmDialog}
      {blocked && <Modal title={`Não foi possível excluir ${blocked.username}`} onClose={() => setBlocked(undefined)}>
        <div className="stack">
          <ImpedimentList impediments={blocked.impediments} />
          <p className="small muted">{blocked.impediments.some((b) => b.code === 'reservations' || b.code === 'sessions')
            ? 'Aguarde a conclusão ou, no console, use a manutenção com reembolso (ela encerra a sessão em andamento).'
            : 'Resolva as pendências acima antes de tentar de novo.'} Nada foi cancelado nem excluído.</p>
          <button type="button" className="btn" onClick={() => setBlocked(undefined)}>Voltar</button>
        </div>
      </Modal>}
      {permissions && <Modal title={`Permissões de ${permissions.username}`} onClose={() => setPermissions(undefined)}>
        <form className="stack" onSubmit={(event) => {
          event.preventDefault();
          void run(async () => {
            await put(`/admin/users/${permissions.userId}/permissions`, {
              version: permissions.version, overrides: permissions.overrides, profile_id: permissions.profile_id || null,
            });
            setPermissions(undefined);
          }, 'Permissões atualizadas.');
        }}>
          <Field label="Perfil de permissão" hint="Além do perfil do papel. Crie e edite perfis em “Perfis de permissão”.">
            <select value={permissions.profile_id ?? ''} onChange={(e) => setPermissions({ ...permissions, profile_id: e.target.value || null })}>
              <option value="">Somente o perfil do papel</option>
              {permissions.profiles?.filter((pr) => !pr.role_code).map((pr) => <option key={pr.id} value={pr.id}>{pr.name}</option>)}
            </select></Field>
          <p className="small muted" style={{ margin: 0 }}>Ajustes individuais (valem por cima do perfil). As permissões marcadas respeitam o papel da pessoa.</p>
          <div className="perm-scroll">
            {(['menu', 'level', 'action'] as const).map((kind) => <fieldset key={kind} className="stack">
              <legend>{{ menu: 'Menus', level: 'Níveis de acesso', action: 'Ações' }[kind]}</legend>
              {permissions.catalog.filter((item) => item.kind === kind).map((item) => (
                <Switch key={item.key} label={kind === 'action' ? permissionLabel(item.label) : item.label}
                  checked={permissions.overrides[item.key] !== false} onChange={(enabled) => {
                    setPermissions((current) => {
                      if (!current) return current;
                      const overrides = { ...current.overrides };
                      if (enabled) delete overrides[item.key];
                      else overrides[item.key] = false;
                      return { ...current, overrides };
                    });
                  }} />
              ))}
            </fieldset>)}
          </div>
          <div className="row">
            <BusyButton className="btn primary" type="submit" busy={busy} busyLabel="Salvando…" disabled={busy}>Salvar permissões</BusyButton>
            <button className="btn" type="button" disabled={busy} onClick={() => setPermissions({ ...permissions, overrides: {}, profile_id: null })}>Restaurar padrão do papel</button>
          </div>
        </form>
      </Modal>}
    </div>
  );
}

export function Notifications() {
  const t = useApi<R[]>('/admin/notification-templates');
  const d = useApi<R[]>('/admin/notification-deliveries');
  const onlyFailed = useSearchParams()?.get('status') === 'failed';
  const deliveries = useReveal(onlyFailed, Boolean(d.data));
  const [edit, setEdit] = useState<R | null>(null);
  const { run, msg, busy } = useAction();
  const [saving, setSaving] = useState(false);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Sistema" title="Notificações" subtitle="Modelos de mensagem, entregas, falhas e reenvio. Variáveis entre chaves, ex.: {nome_usuario}." />
      {msg}
      {edit && <Modal title={`Editar ${eventLabel(String(edit.code))} · ${CHANNEL_LABEL[String(edit.channel)] ?? String(edit.channel)}`} onClose={() => setEdit(null)}>
        <div className="stack">
        <Field label="Assunto / título"><input maxLength={200} value={String(edit.subject)} onChange={(e) => setEdit({ ...edit, subject: e.target.value })} /></Field>
        <Field label="Texto"><textarea maxLength={50000} value={String(edit.body_text)} onChange={(e) => setEdit({ ...edit, body_text: e.target.value })} /></Field>
        {edit.channel === 'email' && <Field label="HTML"><textarea maxLength={50000} value={String(edit.body_html)} onChange={(e) => setEdit({ ...edit, body_html: e.target.value })} /></Field>}
        <div className="row"><BusyButton busy={saving} busyLabel="Salvando…" className="btn primary" disabled={busy} onClick={() => run(async () => {
          setSaving(true);
          try { await put(`/admin/notification-templates/${edit.id}`, { subject: edit.subject, body_text: edit.body_text, body_html: edit.body_html, active: edit.active }); setEdit(null); t.reload(); }
          finally { setSaving(false); }
        }, 'Modelo salvo.')}>Salvar</BusyButton>
          <button className="btn" onClick={() => setEdit(null)}>Cancelar</button></div></div></Modal>}
      <section className="card"><h2>Modelos de mensagem</h2><DataTable rows={t.data} error={t.error?.message} cols={[['Modelo', (r) => <span title={String(r.code)}>{eventLabel(String(r.code))}</span>], ['Canal', (r) => CHANNEL_LABEL[String(r.channel)] ?? String(r.channel)], ['Assunto', (r) => String(r.subject)], ['Versão', (r) => String(r.version)],
        ['', (r) => <DropdownActions label={`Ações do modelo ${eventLabel(String(r.code))}`} actions={[{ id: 'edit', label: 'Editar', execute: () => setEdit(r) }]} />]]} /></section>
      <section className="card" ref={deliveries}><h2>Entregas de e-mail</h2>
        {onlyFailed && <p className="small">Mostrando só as falhas. <Link className="link-purple" href="/admin/notificacoes">Ver todas</Link></p>}
        <DataTable rows={onlyFailed ? d.data?.filter((r) => r.status === 'failed') ?? null : d.data} error={d.error?.message} cols={[['Quando', (r) => dateTime(String(r.created_at))], ['Evento', (r) => <span title={String(r.event_code)}>{eventLabel(String(r.event_code))}</span>], ['Para', (r) => String(r.to_address)],
        ['Status', (r) => <span className={`pill ${r.status === 'failed' ? 'red' : r.status === 'sent' ? 'green' : ''}`}>{DELIVERY_STATUS[String(r.status)] ?? String(r.status)}</span>], ['Tentativas', (r) => String(r.attempts)], ['Erro', (r) => String(r.last_error || '')],
        ['', (r) => r.status === 'failed' ? <DropdownActions label={`Ações da entrega ${String(r.id)}`} actions={[{ id: 'retry', label: 'Reenviar', execute: () => run(async () => { await post(`/admin/notification-deliveries/${r.id}/retry`); d.reload(); }, 'Reenvio solicitado.') }]} /> : null]]} /></section>
    </div>
  );
}

export function Support() {
  const [opened, setOpened] = useState<{ id: string; subject: string; hidden: boolean } | null>(null);
  const [status, setStatus] = useState('open');
  const [query, setQuery] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const days = (from ? `&date_from=${from}` : '') + (to ? `&date_to=${to}` : '');
  const list = usePaged<R>(`/admin/support/tickets?status=${status}&q=${encodeURIComponent(query)}${days}`, 200);
  const { run, msg } = useAction();
  return (
    <div className="stack">
      <AdminHeader eyebrow="Atendimento" title="Suporte" />
      {msg}
      <FilterBar>
        <Field label="Situação"><select value={status} onChange={(e) => setStatus(e.target.value)}><option value="open">Abertos</option><option value="in_progress">Em andamento</option><option value="resolved">Resolvidos</option><option value="closed">Fechados</option><option value="">Todos</option></select></Field>
        <Field label="Buscar chamados"><input type="search" placeholder="Assunto, usuário ou ID" value={query} onChange={(e) => { setQuery(e.target.value); if (e.target.value.trim()) setStatus(''); }} /></Field>
        <DateFilter label="Atualizado a partir de" value={from} max={to || undefined} onChange={setFrom} />
        <DateFilter label="Atualizado até" value={to} min={from || undefined} onChange={setTo} />
      </FilterBar>
      <section className="card"><h2>Chamados de suporte</h2><DataTable limit={PAGE_SIZE} rows={list.rows} error={list.error?.message} cols={[['Assunto', (r) => (
        <div><button type="button" className="link-purple" onClick={() => setOpened({ id: String(r.id), subject: String(r.subject), hidden: Boolean(r.hidden_by_user_at) })}>{String(r.subject)}</button>
          {Boolean(r.hidden_by_user_at) && <div className="small muted">Removido da lista pelo usuário em {dateTime(String(r.hidden_by_user_at))}</div>}</div>
      )], ['Usuário', (r) => String(r.username)], ['Categoria', (r) => TICKET_CATEGORY[String(r.category)] ?? 'Outra'],
        ['Prioridade', (r) => <span className={`pill ${PRIORITY_TONE[String(r.priority)] ?? ''}`}>{TICKET_PRIORITY[String(r.priority)] ?? '—'}</span>], ['Atualizado', (r) => dateTime(String(r.updated_at))],
        ['Status', (r) => <TicketStatus id={String(r.id)} subject={String(r.subject)} status={String(r.status)} run={run} onSaved={list.reload} />]]} /><Pager list={list} /></section>
      {opened && <Modal title={opened.subject} onClose={() => { setOpened(null); list.reload(); }}><AdminTicket key={opened.id} id={opened.id} hidden={opened.hidden} inDialog /></Modal>}
    </div>
  );
}

export function Lgpd() {
  const list = useApi<R[]>('/admin/data-requests');
  const { run, msg } = useAction();
  const [ask, askDialog] = useAsk();
  return (
    <div className="stack">
      <AdminHeader eyebrow="Atendimento" title="Solicitações LGPD" subtitle="Exclusão exige confirmação do titular e preserva provas legais e contratuais sob acesso restrito." />
      {msg}
      <section className="card"><h2>Solicitações LGPD</h2><DataTable limit={5} rows={list.data} error={list.error?.message} cols={[['Usuário', (r) => String(r.username)], ['Tipo', (r) => DATA_REQUEST_TYPE[String(r.request_type)] ?? 'Outro'], ['Detalhes', (r) => String(r.details)],
        ['Status', (r) => DATA_REQUEST_STATUS[String(r.status)] ?? 'Indefinido'], ['Criada', (r) => dateTime(String(r.created_at))],
        ['', (r) => ['open', 'in_progress'].includes(String(r.status)) && r.execution_state !== 'cleanup_pending' ? <DropdownActions label={`Ações da solicitação de ${String(r.username)}`} actions={(['in_progress', 'completed', 'rejected'] as const).filter((status) => r.request_type !== 'deletion' || status !== 'completed').map((status) => ({ id: status, label: DR_STATUS_PT[status], execute: async () => {
          const resolution = await ask({ title: `Solicitação LGPD: ${DR_STATUS_PT[status]}`, label: 'Registro da resolução', confirm: DR_STATUS_PT[status], danger: status === 'rejected' });
          if (resolution) run(async () => { await post(`/admin/data-requests/${r.id}/resolve`, { status, resolution }); list.reload(); }, 'Atualizado.');
        } }))} /> : String(r.resolution || '')]]} /></section>
      {askDialog}
    </div>
  );
}

const AUDIT_FILTERS = { table_name: '', record_id: '', source: '', action: '', from: '', to: '' };
const AUDIT_SOURCE: Record<string, string> = { db_trigger: 'Banco de dados', app: 'Aplicação' };

export function Audit() {
  const [draft, setDraft] = useState(AUDIT_FILTERS);
  const [query, setQuery] = useState('');
  const list = usePaged<R>(`/admin/audit?limit=300${query}`, 300);
  const [filtering, setFiltering] = useState(false);
  if (filtering && !list.loading) setFiltering(false);
  const [exporting, setExporting] = useState(false);
  const reportOf = (rows: R[]) => ({ title: 'Auditoria', headers: ['Quando', 'Origem', 'Ação', 'Tabela', 'Registro', 'Ator', 'Campos', 'Motivo'],
    excelWidths: [132, 112, 210, 155, 223, 115, 305, 345],
    printWidths: [11, 8, 14, 10, 14, 8, 17, 18],
    rows: rows.map((r) => [dateTime(String(r.occurred_at)), AUDIT_SOURCE[String(r.source)] ?? 'Outra',
      String(r.action), String(r.table_name ?? ''), String(r.record_id ?? ''), String(r.actor_username || 'Sistema'),
      ((r.changed_fields as string[]) || []).join(', '), String(r.reason ?? '')]) });
  async function exportAll(save: (report: ReturnType<typeof reportOf>, subtitle: string) => void) {
    setExporting(true);
    try {
      const report = reportOf(await get<R[]>(`/admin/audit?limit=1000${query}`));
      const count = report.rows.length.toLocaleString('pt-BR');
      const partial = report.rows.length >= 1000 && list.total > report.rows.length;
      const summary = partial ? `${count} mais recentes de ${list.total.toLocaleString('pt-BR')} registros` : `${count} registros`;
      if (partial) toast('warn', `O arquivo traz só os ${summary}. Use os filtros para exportar o restante.`);
      save(report, summary);
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível exportar a auditoria.');
    } finally { setExporting(false); }
  }
  function applyQuery(next: string) {
    if (next === query) return;
    list.setData(null);
    setQuery(next);
  }
  const [detail, setDetail] = useState<{ title: string; json: string } | null>(null);
  const [copied, setCopied] = useState(false);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Sistema" title="Auditoria" subtitle="Alterações no banco de dados e ações administrativas.">
        <ExportButtons disabled={list.loading || exporting || Boolean(list.error) || !list.total}
          onPdf={() => void exportAll((report, count) => downloadReportPdf('Relatório de auditoria', count, [report], 'timedefora-auditoria.pdf', { landscape: true }))}
          onExcel={() => void exportAll((report, count) => exportExcel('auditoria', [report], { title: 'Relatório de auditoria', subtitle: `${count} · Emitido em ${dateTime(new Date().toISOString())}` }))} />
      </AdminHeader>
      <form className="card stack audit-filters" onSubmit={(e) => {
        e.preventDefault();
        const { from, to, ...fields } = draft;
        const params = new URLSearchParams();
        Object.entries(fields).forEach(([key, value]) => { if (value.trim()) params.set(key, value.trim()); });
        if (from) params.set('date_from', from + 'T00:00:00-03:00');
        if (to) params.set('date_to', new Date(Date.parse(to + 'T00:00:00-03:00') + 86400000).toISOString());
        setFiltering(true);
        applyQuery(params.size ? '&' + params.toString() : '');
      }}>
        <div className="audit-filter-grid">
          <label className="field">Tabela<select value={draft.table_name} onChange={(e) => setDraft({ ...draft, table_name: e.target.value })}>
            <option value="">Todas</option>{Object.entries(AUDIT_TABLES).sort((a, b) => a[1].localeCompare(b[1], 'pt-BR')).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select></label>
          <label className="field">ID do registro<input maxLength={50} value={draft.record_id} onChange={(e) => setDraft({ ...draft, record_id: e.target.value })} /></label>
          <label className="field">Código da ação<input maxLength={50} value={draft.action} onChange={(e) => setDraft({ ...draft, action: e.target.value })} /></label>
          <label className="field">Origem<select value={draft.source} onChange={(e) => setDraft({ ...draft, source: e.target.value })}>
            <option value="">Todas</option>{Object.entries(AUDIT_SOURCE).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select></label>
          <DateFilter label="Data inicial" value={draft.from} max={draft.to} onChange={(from) => setDraft({ ...draft, from })} />
          <DateFilter label="Data final" value={draft.to} min={draft.from} onChange={(to) => setDraft({ ...draft, to })} />
        </div>
        <div className="row"><BusyButton compact type="submit" className="btn primary" busy={filtering && list.loading} busyLabel="Filtrando…">Filtrar</BusyButton><button className="btn" type="button" onClick={() => {
          setDraft(AUDIT_FILTERS); applyQuery('');
        }}>Limpar filtros</button></div>
      </form>
      <section className="card audit-events">
        <h2>Eventos de auditoria</h2>
        <DataTable mobileCards="tablet" rows={list.rows} limit={PAGE_SIZE} error={list.error?.message} cols={[
          ['Quando', (r) => <time className="audit-date" dateTime={String(r.occurred_at)}>{dateTime(String(r.occurred_at))}</time>],
          ['Evento', (r) => {
            const action = String(r.action);
            const source = AUDIT_SOURCE[String(r.source)] ?? 'Outra';
            return <div className="audit-cell"><strong className="audit-text" title={action}>{auditAction(action)}</strong>
              <span className="pill" title={source}>{source}</span></div>;
          }],
          ['Registro', (r) => {
            const tableName = String(r.table_name || '—');
            const recordId = r.record_id ? String(r.record_id) : '';
            return <div className="audit-cell"><strong className="audit-text" title={tableName}>{auditTable(tableName)}</strong>
              {recordId ? <code title={recordId}>{recordId.slice(0, 8)}</code> : null}</div>;
          }],
          ['Ator', (r) => {
            const actor = String(r.actor_username || 'Sistema');
            return <span className="audit-text" title={actor}>{actor}</span>;
          }],
          ['Alterações', (r) => {
            const changes = auditChanges(r, FIELD_LABELS);
            const codes = ((r.changed_fields as string[]) || []).join(', ') || changes;
            const reason = r.reason ? String(r.reason) : '';
            return <div className="audit-cell">
              <span className="audit-text" title={codes}>{changes}</span>
              {reason ? <span className="muted audit-text" title={reason}>{reason}</span> : null}</div>;
          }],
          ['Detalhes', (r) => <button type="button" className="btn audit-details-button" onClick={() => {
            setCopied(false);
            setDetail({
              title: `${auditAction(String(r.action))} (${r.action}) · ${auditTable(String(r.table_name || '—'))} · ${dateTime(String(r.occurred_at))}`,
              json: JSON.stringify({ antes: r.old_data, depois: r.new_data, ...((r.details as object) || {}) }, null, 2),
            });
          }}>Ver detalhes</button>],
        ]} />
        <Pager list={list} />
      </section>
      {detail && (
        <Modal title="Detalhes do registro de auditoria" onClose={() => setDetail(null)}>
          <div className="stack">
            <p className="small muted" style={{ margin: 0 }}>{detail.title}</p>
            <pre className="audit-json" tabIndex={0} aria-label="Conteúdo do registro">{detail.json}</pre>
            <div className="row">
              <button className="btn primary" onClick={async () => {
                try { await navigator.clipboard.writeText(detail.json); setCopied(true); toast('ok', 'Detalhes copiados.'); }
                catch { toast('error', 'Não foi possível copiar. Selecione o texto e use Ctrl+C.'); }
              }}><Copy size={16} aria-hidden />{copied ? 'Copiado!' : 'Copiar detalhes'}</button>
              <button className="btn" onClick={() => setDetail(null)}>Fechar</button>
            </div>
          </div>
        </Modal>)}
    </div>
  );
}

const POLICY_KIND_PT: Record<string, string> = {
  terms: 'Termos de uso',
  privacy: 'Privacidade',
  cancellation: 'Cancelamento / Conexão',
  owner_terms: 'Termos do proprietário',
  streamer_terms: 'Termos do streamer',
};

type StreamerTermsSchedule = {
  current: { version: string; published_at: string } | null;
  scheduled: { id: string; version: string; title: string; announced_at: string; scheduled_for: string } | null;
  notice_days: number;
  linked: number;
  notified: { username: string; full_name: string | null; notified_at: string; linked: boolean }[];
};

// Card 604: versão vigente x agendada dos Termos do Streamer (só superadministrador; para os demais, não aparece).
function StreamerTermsVigencia({ reloadKey, busy, onPublishNow }: { reloadKey: unknown; busy: boolean; onPublishNow: (id: string, reason: string) => void }) {
  const api = useApi<StreamerTermsSchedule>('/admin/policies/streamer-terms');
  const reload = api.reload;
  const [reason, setReason] = useState('');
  useEffect(() => { void reload(); }, [reloadKey, reload]);
  const d = api.data;
  if (!d) return null;
  const next = d.scheduled;
  return (
    <div className="stack" style={{ gap: 8 }}>
      <h3>Termos do Streamer: vigência</h3>
      <p className="small" style={{ margin: 0 }}>
        Vigente: <strong>{d.current ? `versão ${d.current.version}` : 'nenhuma'}</strong>.{' '}
        {next
          ? <>Agendada: <strong>versão {next.version}</strong>, vale a partir de <strong>{dateTime(next.scheduled_for)}</strong> (avisada em {dateTime(next.announced_at)}).</>
          : <>Nenhuma versão agendada. Uma nova versão publicada passa a valer {d.notice_days} dia(s) depois.</>}
      </p>
      {next && <>
        <details>
          <summary className="small">Avisados: {d.notified.filter((n) => n.linked).length} de {d.linked} streamer(s) vinculado(s)</summary>
          <ul className="small">
            {d.notified.map((n) => <li key={n.username}>{n.full_name || n.username} (@{n.username}), em {dateTime(n.notified_at)}{n.linked ? '' : ' (não está mais vinculado)'}</li>)}
          </ul>
        </details>
        <Field label="Motivo para antecipar a vigência"><input maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        <div className="row"><button type="button" className="btn sm" disabled={busy || reason.trim().length < 3} onClick={() => onPublishNow(next.id, reason.trim())}>Valer agora, sem prazo de aviso</button></div>
      </>}
    </div>
  );
}

export function Settings() {
  const pol = useApi<R[]>('/admin/policies');
  const [p, setP] = useState({ kind: 'cancellation', version: '', title: '', body: '', publish: false, requires_legal_review: true, immediate: false, reason: '', change_summary: '' });
  const streamerPublish = p.kind === 'streamer_terms' && p.publish;
  const [editing, setEditing] = useState<{ id: string; kind: string; version: string; title: string; body: string; requires_legal_review: boolean; change_summary: string } | null>(null);
  const { run, msg, busy } = useAction();
  const [confirmPub, pubDialog] = useConfirm();
  const [sending, setSending] = useState('');   // 'create', 'edit' ou o id em publicação
  const send = (key: string, request: () => Promise<void>, ok: string) => run(async () => {
    setSending(key);
    try { await request(); } finally { setSending(''); }
  }, ok);
  const isConnVersion = (v: unknown) => String(v || '').startsWith('MEL-0015-');
  // Card 655: sem a coluna no servidor (migração 152 e reinício), o resumo se perderia: o campo não aparece.
  const hasSummary = !!pol.data?.some((r) => 'change_summary' in r);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Sistema" title="Políticas" subtitle="Termos de uso, privacidade, cancelamento e proprietários. Rascunhos em revisão podem ser editados e só podem ser publicados após revisão jurídica e preenchimento do fornecedor nos Parâmetros." />
      {msg}
      {pubDialog}
      <Alert inline kind="info"><span>Os dados do fornecedor, e-mails monitorados e a ativação dos requisitos de conexão (<code>MEL-0015-*</code>) ficam em <a className="link-purple" href="/admin/parametros">Parâmetros</a>.</span></Alert>
      <section className="card stack compact-policy-card"><h2>Nova versão ou rascunho</h2>
        <div className="grid3">
          <Field label="Tipo"><select value={p.kind} onChange={(e) => setP({ ...p, kind: e.target.value })}><option value="terms">Termos de uso</option><option value="privacy">Privacidade</option><option value="cancellation">Cancelamento / Conexão</option><option value="owner_terms">Termos do proprietário</option><option value="streamer_terms">Termos do streamer</option></select></Field>
          <Field label="Versão"><input maxLength={60} value={p.version} onChange={(e) => setP({ ...p, version: e.target.value })} /></Field>
          <Field label="Título"><input maxLength={200} value={p.title} onChange={(e) => setP({ ...p, title: e.target.value })} /></Field>
        </div>
        <Field label="Texto"><textarea maxLength={50000} style={{ minHeight: 108 }} value={p.body} onChange={(e) => setP({ ...p, body: e.target.value })} /></Field>
        {hasSummary && <Field label="O que mudou (opcional)" hint="Uma linha por item. Aparece em destaque no novo aceite e no histórico público."><textarea maxLength={2000} style={{ minHeight: 72 }} value={p.change_summary} onChange={(e) => setP({ ...p, change_summary: e.target.value })} /></Field>}
        <div className="row" style={{ gap: 16, flexWrap: 'wrap' }}>
          <Switch checked={p.requires_legal_review} onChange={(v) => setP({ ...p, requires_legal_review: v, publish: v ? false : p.publish })} label="Pendente de revisão jurídica" />
          <Switch checked={p.publish} disabled={p.requires_legal_review || isConnVersion(p.version)} onChange={(v) => setP({ ...p, publish: v })} label="Publicar imediatamente como vigente" />
        </div>
        {streamerPublish && (
          <div className="stack" style={{ gap: 8 }}>
            <p className="small muted" style={{ margin: 0 }}>A versão passa a valer depois do prazo de aviso definido em Parâmetros. Os streamers vinculados recebem a data por e-mail e no site; até lá vale a versão atual.</p>
            <Switch checked={p.immediate} onChange={(v) => setP({ ...p, immediate: v })} label="Vigência imediata (sem prazo de aviso)" />
            {p.immediate && <Field label="Motivo da vigência imediata"><input maxLength={500} value={p.reason} onChange={(e) => setP({ ...p, reason: e.target.value })} /></Field>}
          </div>
        )}
        <div className="row">
          <BusyButton busy={sending === 'create'} busyLabel={p.publish ? 'Publicando…' : 'Salvando…'} className="btn primary" disabled={busy || (streamerPublish && p.immediate && p.reason.trim().length < 3)} onClick={() => send('create', async () => { await post('/admin/policies', { ...p, immediate: streamerPublish && p.immediate }); setP({ ...p, version: '', title: '', body: '', immediate: false, reason: '', change_summary: '' }); pol.reload(); }, !p.publish ? 'Rascunho salvo.' : streamerPublish && !p.immediate ? 'Nova versão agendada e streamers avisados.' : 'Nova versão publicada.')}>
            {p.publish ? 'Publicar nova versão' : 'Salvar rascunho'}
          </BusyButton>
        </div>
        <StreamerTermsVigencia reloadKey={pol.data} busy={busy} onPublishNow={async (id, reason) => {
          if (!await confirmPub({
            title: 'Fazer a versão agendada valer agora?',
            message: 'O prazo de aviso deixa de existir: o novo aceite passa a ser exigido imediatamente.',
            confirm: 'Valer agora',
          })) return;
          await send(id, async () => { await post(`/admin/policies/${id}/publish`, { immediate: true, reason }); pol.reload(); }, 'Versão em vigor.');
        }} />
        <DataTable limit={15} rows={pol.data} error={pol.error?.message} cols={[
          ['Tipo', (r) => POLICY_KIND_PT[String(r.kind)] || String(r.kind)],
          ['Versão', (r) => String(r.version)],
          ['Situação', (r) => {
            if (r.is_current) return 'Vigente';
            if (r.superseded_at) return 'Substituída antes de valer';
            if (r.scheduled_for) return `Agendada para ${dateTime(r.scheduled_for as string)}`;
            if (r.published_at) return 'Histórica';
            const markers = Array.isArray(r.unresolved_markers) ? r.unresolved_markers.length : 0;
            if (r.requires_legal_review) return markers ? `Rascunho (${markers} lacuna(s))` : 'Aguardando revisão jurídica';
            return isConnVersion(r.version) ? 'Aprovado (ativar em Parâmetros)' : 'Pronto para publicar';
          }],
          ['Publicada', (r) => (r.superseded_at ? 'Não chegou a valer' : r.published_at ? dateTime(r.published_at as string) : 'Não publicada')],
          ['Ações', (r) => {
            const canEdit = !r.is_current && !r.published_at && !r.has_acceptances;
            const canPublish = !r.is_current && !r.scheduled_for && !r.superseded_at && !r.requires_legal_review && !isConnVersion(r.version) && !(Array.isArray(r.unresolved_markers) && r.unresolved_markers.length > 0);
            return (
              <div className="row" style={{ gap: 6 }}>
                {canEdit && (
                  <button className="btn sm" onClick={() => setEditing({
                    id: String(r.id),
                    kind: String(r.kind),
                    version: String(r.version),
                    title: String(r.title || ''),
                    body: String(r.body || ''),
                    requires_legal_review: Boolean(r.requires_legal_review),
                    change_summary: String(r.change_summary || ''),
                  })}>Editar rascunho</button>
                )}
                {canPublish && (
                  <BusyButton compact busy={sending === String(r.id)} busyLabel="Publicando…" className="btn sm primary" disabled={busy} onClick={async () => {
                    if (!await confirmPub({
                      title: `Publicar ${String(r.version)} como versão vigente?`,
                      message: r.kind === 'streamer_terms'
                        ? 'A versão será agendada: os streamers vinculados são avisados da data e a atual vale até lá.'
                        : 'A versão anterior do mesmo tipo deixará de ser vigente e novos aceites passarão a usar este texto.',
                      confirm: 'Publicar',
                    })) return;
                    await send(String(r.id), async () => { await post(`/admin/policies/${String(r.id)}/publish`, {}); pol.reload(); }, r.kind === 'streamer_terms' ? 'Versão agendada e streamers avisados.' : 'Versão publicada como vigente.');
                  }}>Publicar</BusyButton>
                )}
              </div>
            );
          }],
        ]} />
      </section>
      {editing && (
        <Modal title={`Editar rascunho — ${editing.version}`} onClose={() => setEditing(null)}>
          <div className="stack">
            <p className="small muted" style={{ margin: 0 }}>
              Tipo: <strong>{POLICY_KIND_PT[editing.kind] || editing.kind}</strong>. Remova todas as lacunas <code>[PREENCHER...]</code>, <code>[COMPLETAR...]</code>, <code>[VALIDAR...]</code> e <code>MINUTA</code> antes de desmarcar a revisão jurídica.
            </p>
            <Field label="Título"><input maxLength={200} value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} /></Field>
            <Field label="Texto"><textarea maxLength={50000} style={{ minHeight: 240 }} value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} /></Field>
            {hasSummary && <Field label="O que mudou (opcional)" hint="Uma linha por item."><textarea maxLength={2000} style={{ minHeight: 72 }} value={editing.change_summary} onChange={(e) => setEditing({ ...editing, change_summary: e.target.value })} /></Field>}
            <Switch checked={editing.requires_legal_review} onChange={(v) => setEditing({ ...editing, requires_legal_review: v })} label="Ainda exige revisão jurídica (bloqueia publicação/ativação)" />
            <div className="row">
              <BusyButton busy={sending === 'edit'} busyLabel="Salvando…" className="btn primary" disabled={busy} onClick={() => send('edit', async () => {
                await put(`/admin/policies/${editing.id}`, {
                  title: editing.title,
                  body: editing.body,
                  requires_legal_review: editing.requires_legal_review,
                  change_summary: editing.change_summary,
                });
                setEditing(null);
                pol.reload();
              }, 'Rascunho atualizado.')}>Salvar alterações</BusyButton>
              <button className="btn" onClick={() => setEditing(null)}>Cancelar</button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import {
  Activity, Bell, Bot, CalendarDays, FlaskConical, ClipboardList, CreditCard, FileCheck, Gamepad2, Headphones,
  ChevronDown, LayoutDashboard, ListOrdered, Menu, Monitor, Network,
  ListChecks, Megaphone, Wrench, Radio, Server, Settings2, Shield, Star, SlidersHorizontal, Tags, UserCheck, Users, type LucideIcon,
} from 'lucide-react';
import { usePathname } from 'next/navigation';
import AdminPopups from '@/components/admin/AdminPopups';
import RequireAuth from '@/components/RequireAuth';
import { Alert } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';
import { useSeesMoney } from '@/lib/useSeesMoney';
import PayoutReminder from '@/components/admin/PayoutReminder';
import { useApi } from '@/lib/hooks';
import styles from './menu.module.css';

type OwnerReviewSummary = { status: string };

const SECTIONS: [string, string, string][] = [
  ['', 'Visão geral', 'operator'], ['agora', 'Agora', 'operator'], ['consoles', 'Consoles e conexão', 'operator'],
  ['contas-psn', 'Contas PSN', 'admin'], ['jogos', 'Jogos', 'operator'],
  ['agenda', 'Vínculos e calendário', 'operator'], ['agentes', 'Agentes e dispositivos', 'operator'], ['precos', 'Preços e cupons', 'operator'],
  ['filas', 'Filas', 'operator'], ['reservas', 'Reservas', 'operator'], ['sessoes', 'Sessões e incidentes', 'operator'],
  ['transmissoes', 'Transmissões', 'operator'], ['financeiro', 'Financeiro e relatórios', 'admin'], ['usuarios', 'Usuários e permissões', 'operator'],
  ['notificacoes', 'Notificações', 'admin'], ['suporte', 'Suporte', 'operator'], ['avaliacoes', 'Avaliações', 'operator'], ['lgpd', 'Solicitações LGPD', 'admin'],
  ['auditoria', 'Auditoria', 'admin'], ['parametros', 'Parâmetros', 'admin'], ['configuracoes', 'Políticas', 'admin'],
  ['aprovacoes', 'Aprovação de consoles', 'admin'], ['repasses', 'Repasses a proprietários', 'admin'],
  ['roteiros', 'Roteiros de abertura', 'operator'], ['simulador-pagamentos', 'Simulador de pagamentos', 'admin'],
  ['streamers', 'Streamers', 'admin'],
  ['ia', 'Assistente de IA', 'superadmin'],
  ['sistema', 'Manutenção e banco', 'superadmin'],
];
// Ficam soltas no topo do menu; as demais entram no grupo do seu assunto.
const PINNED = ['', 'agora', 'consoles'];
const GROUPS: [string, string[]][] = [
  ['Operação', ['filas', 'reservas', 'sessoes', 'transmissoes', 'agenda']],
  ['Consoles', ['agentes', 'aprovacoes', 'contas-psn', 'roteiros']],
  ['Catálogo', ['jogos', 'precos']],
  ['Financeiro', ['financeiro', 'streamers', 'repasses', 'simulador-pagamentos']],
  ['Atendimento', ['suporte', 'avaliacoes', 'lgpd']],
  ['Sistema', ['sistema', 'usuarios', 'parametros', 'configuracoes', 'notificacoes', 'auditoria', 'ia']],
];
// Telas que seguem a permissão de outro menu (a API de streamers exige o menu Financeiro).
const MENU_KEY: Record<string, string> = { streamers: 'financeiro', agora: 'consoles' };
// Telas só de dinheiro: somem para quem não abre o Financeiro (a API também recusa).
const MONEY_ONLY = ['repasses', 'simulador-pagamentos'];
// Card 585: telas que o dono abre no dia a dia; o aviso de repasse aparece no topo delas.
const REMINDER_PAGES = ['sessoes', 'aprovacoes'];
const groupOf = (section: string) => GROUPS.find(([, keys]) => keys.includes(section))?.[0];
const RANK: Record<string, number> = { client: 0, operator: 1, admin: 2, superadmin: 3 };

const NAV_ICONS: Record<string, LucideIcon> = {
  '': LayoutDashboard, agora: Activity, consoles: Monitor, 'contas-psn': Network,
  jogos: Gamepad2, agenda: CalendarDays, agentes: Server, precos: Tags, filas: ListOrdered,
  reservas: ClipboardList, sessoes: Monitor, transmissoes: Radio, financeiro: CreditCard,
  usuarios: Users, notificacoes: Bell, suporte: Headphones, avaliacoes: Star, lgpd: Shield,
  auditoria: FileCheck, parametros: SlidersHorizontal, configuracoes: Settings2, aprovacoes: UserCheck, repasses: CreditCard, roteiros: ListChecks, 'simulador-pagamentos': FlaskConical, ia: Bot, streamers: Megaphone, sistema: Wrench,
};

function Guard({ children }: { children: React.ReactNode }) {
  const { me } = useAuth();
  const seesMoney = useSeesMoney();
  const path = usePathname();
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [syncedReviews, setSyncedReviews] = useState<OwnerReviewSummary[] | null>(null);
  const [syncError, setSyncError] = useState(false);
  const here = path.split('/')[2] ?? '';
  const isApprovalsPage = here === 'aprovacoes';
  const staffOk = isStaff(me)
    && (me!.admin_mfa_required === false || (me!.mfa_enabled && me!.mfa_verified));
  const isSuper = Boolean(me?.roles.includes('superadmin'));
  const rank = me ? Math.max(0, ...me.roles.map((r) => RANK[r] ?? 0)) : 0;
  const overrides = me?.permission_overrides ?? {};
  const canSeeAlerts = staffOk && rank >= RANK.admin && overrides['level:admin'] !== false;
  const canSeeApprovals = canSeeAlerts && (isSuper || overrides['menu:aprovacoes'] !== false);
  const {
    data: reviewData,
    error: reviewError,
  } = useApi<OwnerReviewSummary[]>(
    canSeeApprovals && !isApprovalsPage ? '/admin/owner-reviews' : null,
    30000,
  );

  // só um grupo fica aberto: o da tela atual ao entrar, ou o que a pessoa abrir; no celular o menu fecha ao trocar de tela
  useEffect(() => {
    setMobileOpen(false);
    setOpenGroup(groupOf(here) ?? null);
  }, [here]);
  useEffect(() => {
    const onSync = (event: Event) => {
      const detail = (event as CustomEvent<{ data: OwnerReviewSummary[] | null; error: boolean }>).detail;
      if (!detail) return;
      if (detail.error) {
        setSyncError(true);
        setSyncedReviews(null);
        return;
      }
      setSyncError(false);
      setSyncedReviews(detail.data);
    };
    window.addEventListener('lp:owner-reviews-sync', onSync);
    return () => window.removeEventListener('lp:owner-reviews-sync', onSync);
  }, []);
  useEffect(() => {
    if (!isApprovalsPage || !canSeeApprovals) {
      setSyncError(false);
      setSyncedReviews(null);
    }
  }, [isApprovalsPage, canSeeApprovals]);

  const toggleGroup = (name: string) => setOpenGroup((current) => (current === name ? null : name));
  if (!isStaff(me)) return <Alert inline kind="error">Acesso restrito à equipe timedefora.</Alert>;
  if (me!.admin_mfa_required !== false && !me!.mfa_enabled) return <Alert inline kind="warn"><span>Ative a autenticação em dois fatores em <Link className="link-purple" href="/configuracoes">Configurações</Link> para acessar o painel.</span></Alert>;
  if (me!.admin_mfa_required !== false && !me!.mfa_verified) return <Alert inline kind="warn"><span>Confirme o segundo fator: <Link className="link-purple" href={`/mfa?proximo=${path}`}>verificar código</Link>.</span></Alert>;
  const sections = SECTIONS.filter(([section, , minimum]) =>
    (isSuper || ((seesMoney || !MONEY_ONLY.includes(section)) && overrides[`menu:${MENU_KEY[section] || section || 'overview'}`] !== false))
    && rank >= RANK[minimum] && overrides[`level:${minimum}`] !== false);
  const current = path.split('/')[2] ?? '';
  const denied = SECTIONS.some(([section]) => section === current) && !sections.some(([section]) => section === current);
  const activeReviews = isApprovalsPage ? syncedReviews : reviewData;
  const hasReviewError = isApprovalsPage ? syncError : !!reviewError;
  const pendingApprovals = canSeeApprovals && !hasReviewError && Array.isArray(activeReviews)
    ? activeReviews.filter((item) => item.status === 'submitted').length
    : 0;
  const approvalBadge = pendingApprovals > 99 ? '99+' : String(pendingApprovals);
  const approvalCountLabel = pendingApprovals === 1
    ? '1 console aguardando aprovação'
    : `${pendingApprovals} consoles aguardando aprovação`;
  const link = ([k, label]: [string, string, string]) => {
    const href = `/admin${k ? '/' + k : ''}`;
    const Icon = NAV_ICONS[k];
    const showBadge = k === 'aprovacoes' && pendingApprovals > 0;
    const accessibleLabel = showBadge ? `${label} (${approvalCountLabel})` : label;
    return <Link key={k} href={href} aria-current={path === href ? 'page' : undefined} onClick={() => setMobileOpen(false)}
      aria-label={accessibleLabel}
      className={`${styles.navLink} ${path === href ? 'on' : ''}`}>
      <Icon size={17} aria-hidden /><span className="admin-nav-label">{label}</span>
      {showBadge && <span className={styles.badge} aria-hidden="true">{approvalBadge}</span>}
    </Link>;
  };
  return (
    <div className="admin-grid">
      <div className={`admin-navigation ${styles.navigation}`}>
        <div className="admin-nav-heading">
          <div className="small dim admin-role">Papel: {me!.roles.filter((r) => r !== 'client').join(', ')}</div>
        </div>
        <button type="button" className={`btn ${styles.mobileToggle}`} aria-expanded={mobileOpen} aria-controls="admin-sections" onClick={() => setMobileOpen(!mobileOpen)}>
          <Menu size={18} aria-hidden /><span>Menu: <b>{SECTIONS.find(([section]) => section === current)?.[1] ?? 'Painel'}</b></span><ChevronDown size={18} aria-hidden />
        </button>
        <nav id="admin-sections" className={`admin-nav ${styles.nav}`} data-open={mobileOpen} aria-label="Seções do painel">
          {sections.filter(([section]) => PINNED.includes(section)).map(link)}
          {GROUPS.map(([name, keys]) => {
            // só aparecem as telas liberadas para a pessoa; grupo sem nenhuma não é mostrado
            const items = keys.map((key) => sections.find(([section]) => section === key)).filter((item): item is [string, string, string] => !!item);
            if (!items.length) return null;
            const open = openGroup === name;
            const holdsCurrent = keys.includes(current);
            const showGroupBadge = name === 'Consoles' && !open && pendingApprovals > 0;
            return (
              <div key={name} className={styles.group}>
                <button type="button" className={styles.groupToggle} aria-expanded={open} data-current={holdsCurrent}
                  aria-label={showGroupBadge ? `${name} (${approvalCountLabel})` : undefined}
                  onClick={() => toggleGroup(name)}>
                  <span>{name}</span><ChevronDown size={16} aria-hidden />
                  {showGroupBadge && <span className={styles.badge} aria-hidden="true">{approvalBadge}</span>}
                </button>
                {open && <div className={styles.items}>{items.map(link)}</div>}
              </div>
            );
          })}
        </nav>
      </div>
      <div style={{ minWidth: 0 }}>{denied ? <Alert inline kind="error">Você não tem acesso a esta seção.</Alert> :
        <>{REMINDER_PAGES.includes(here) && <PayoutReminder />}{children}</>}</div>
      {canSeeAlerts && <AdminPopups key={me!.id} userId={me!.id} />}
    </div>
  );
}
function GuardBoundary({ children }: { children: React.ReactNode }) {
  const { me } = useAuth();
  return <Guard key={me?.id ?? ''}>{children}</Guard>;
}
export default function AdminLayout({ children }: { children: React.ReactNode }) {
  return <RequireAuth><GuardBoundary>{children}</GuardBoundary></RequireAuth>;
}

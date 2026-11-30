'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import {
  Bell, CalendarDays, FlaskConical, ClipboardList, CreditCard, FileCheck, Gamepad2, Headphones,
  ChevronDown, LayoutDashboard, ListOrdered, Menu, Monitor, Network, PanelLeftClose, PanelLeftOpen,
  ListChecks, Radio, Server, Settings2, Shield, Star, SlidersHorizontal, Tags, UserCheck, Users, type LucideIcon,
} from 'lucide-react';
import { usePathname } from 'next/navigation';
import RequireAuth from '@/components/RequireAuth';
import { Alert } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';
import styles from './menu.module.css';

const SECTIONS: [string, string, string][] = [
  ['', 'Visão geral', 'operator'], ['consoles', 'Consoles e conexão', 'operator'],
  ['contas-psn', 'Contas PSN', 'admin'], ['jogos', 'Jogos', 'operator'],
  ['agenda', 'Vínculos e calendário', 'operator'], ['agentes', 'Agentes e dispositivos', 'operator'], ['precos', 'Preços e cupons', 'operator'],
  ['filas', 'Filas', 'operator'], ['reservas', 'Reservas', 'operator'], ['sessoes', 'Sessões e incidentes', 'operator'],
  ['transmissoes', 'Transmissões', 'operator'], ['financeiro', 'Financeiro e relatórios', 'admin'], ['usuarios', 'Usuários e permissões', 'operator'],
  ['notificacoes', 'Notificações', 'admin'], ['suporte', 'Suporte', 'operator'], ['avaliacoes', 'Avaliações', 'operator'], ['lgpd', 'Solicitações LGPD', 'admin'],
  ['auditoria', 'Auditoria', 'admin'], ['parametros', 'Parâmetros', 'admin'], ['configuracoes', 'Políticas', 'admin'],
  ['aprovacoes', 'Aprovação de consoles', 'admin'], ['repasses', 'Repasses a proprietários', 'admin'],
  ['roteiros', 'Roteiros de abertura', 'operator'], ['simulador-pagamentos', 'Simulador de pagamentos', 'admin'],
];
// Ficam soltas no topo do menu; as demais entram no grupo do seu assunto.
const PINNED = ['', 'consoles'];
const GROUPS: [string, string[]][] = [
  ['Operação', ['filas', 'reservas', 'sessoes', 'transmissoes', 'agenda']],
  ['Consoles', ['agentes', 'aprovacoes', 'contas-psn', 'roteiros']],
  ['Catálogo', ['jogos', 'precos']],
  ['Financeiro', ['financeiro', 'repasses', 'simulador-pagamentos']],
  ['Atendimento', ['suporte', 'avaliacoes', 'lgpd']],
  ['Sistema', ['usuarios', 'parametros', 'configuracoes', 'notificacoes', 'auditoria']],
];
const groupOf = (section: string) => GROUPS.find(([, keys]) => keys.includes(section))?.[0];
const RANK: Record<string, number> = { client: 0, operator: 1, admin: 2, superadmin: 3 };

const NAV_ICONS: Record<string, LucideIcon> = {
  '': LayoutDashboard, consoles: Monitor, 'contas-psn': Network,
  jogos: Gamepad2, agenda: CalendarDays, agentes: Server, precos: Tags, filas: ListOrdered,
  reservas: ClipboardList, sessoes: Monitor, transmissoes: Radio, financeiro: CreditCard,
  usuarios: Users, notificacoes: Bell, suporte: Headphones, avaliacoes: Star, lgpd: Shield,
  auditoria: FileCheck, parametros: SlidersHorizontal, configuracoes: Settings2, aprovacoes: UserCheck, repasses: CreditCard, roteiros: ListChecks, 'simulador-pagamentos': FlaskConical,
};

function Guard({ children }: { children: React.ReactNode }) {
  const { me } = useAuth();
  const path = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const here = path.split('/')[2] ?? '';
  // só um grupo fica aberto: o da tela atual ao entrar, ou o que a pessoa abrir; no celular o menu fecha ao trocar de tela
  useEffect(() => {
    setMobileOpen(false);
    setOpenGroup(groupOf(here) ?? null);
  }, [here]);
  const toggleGroup = (name: string) => setOpenGroup((current) => (current === name ? null : name));
  if (!isStaff(me)) return <Alert inline kind="error">Acesso restrito à equipe timedefora.</Alert>;
  if (me!.admin_mfa_required !== false && !me!.mfa_enabled) return <Alert inline kind="warn"><span>Ative a autenticação em dois fatores em <Link className="link-purple" href="/configuracoes">Configurações</Link> para acessar o painel.</span></Alert>;
  if (me!.admin_mfa_required !== false && !me!.mfa_verified) return <Alert inline kind="warn"><span>Confirme o segundo fator: <Link className="link-purple" href={`/mfa?proximo=${path}`}>verificar código</Link>.</span></Alert>;
  const rank = Math.max(...me!.roles.map((r) => RANK[r] ?? 0));
  const overrides = me?.permission_overrides ?? {};
  const sections = SECTIONS.filter(([section, , minimum]) =>
    rank >= RANK[minimum] && overrides[`level:${minimum}`] !== false && overrides[`menu:${section || 'overview'}`] !== false);
  const current = path.split('/')[2] ?? '';
  const denied = SECTIONS.some(([section]) => section === current) && !sections.some(([section]) => section === current);
  const link = ([k, label]: [string, string, string]) => {
    const href = `/admin${k ? '/' + k : ''}`;
    const Icon = NAV_ICONS[k];
    return <Link key={k} href={href} aria-current={path === href ? 'page' : undefined} onClick={() => setMobileOpen(false)}
      aria-label={label} title={collapsed ? label : undefined}
      className={`${path === href ? 'on' : ''} ${PINNED.includes(k) ? 'menu-highlight' : ''}`}>
      <Icon size={17} aria-hidden /><span className="admin-nav-label">{label}</span>
    </Link>;
  };
  return (
    <div className={`admin-grid${collapsed ? ' admin-grid-collapsed' : ''}`}>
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
            // no modo só com ícones todos ficam visíveis, separados por uma linha
            const open = collapsed || openGroup === name;
            const holdsCurrent = keys.includes(current);
            return (
              <div key={name} className={styles.group} data-icons={collapsed}>
                {!collapsed && <button type="button" className={styles.groupToggle} aria-expanded={open} data-current={holdsCurrent} onClick={() => toggleGroup(name)}>
                  <span>{name}</span><ChevronDown size={16} aria-hidden />
                </button>}
                {open && <div className={styles.items} data-icons={collapsed}>{items.map(link)}</div>}
              </div>
            );
          })}
        </nav>
        <div className="admin-nav-footer">
          <button className="btn sm admin-nav-toggle" type="button" aria-controls="admin-sections"
            aria-expanded={!collapsed} aria-label={collapsed ? 'Expandir menu lateral' : 'Recolher menu lateral'}
            title={collapsed ? 'Expandir menu lateral' : 'Recolher menu lateral'}
            onClick={() => setCollapsed((value) => !value)}>
            {collapsed ? <PanelLeftOpen size={18} aria-hidden /> : <PanelLeftClose size={18} aria-hidden />}
          </button>
        </div>
      </div>
      <div style={{ minWidth: 0 }}>{denied ? <Alert inline kind="error">Você não tem acesso a esta seção.</Alert> :
        children}</div>
    </div>
  );
}
export default function AdminLayout({ children }: { children: React.ReactNode }) { return <RequireAuth><Guard>{children}</Guard></RequireAuth>; }

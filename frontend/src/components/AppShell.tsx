'use client';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import {
  BadgeDollarSign, Bell, CirclePlay, CreditCard, Gamepad2, Headphones, Heart, Home, Info, Keyboard, ListOrdered, Lock, LogOut, Menu, Monitor, Receipt,
  PanelLeftClose, PanelLeftOpen, Settings, ShieldCheck, ShieldHalf, Smartphone, Tablet, Tag, UserRound, UserRoundPlus, X, Zap,
} from 'lucide-react';
import { useAuth, isStaff, isRestricted } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { useTouchDevice } from '@/lib/touch-prefs';
import { sidebarPortalEntry } from '@/lib/streamerPortal.mjs';
import { useStreamerAccess } from '@/lib/useStreamerAccess';
import Toaster from '@/components/Toaster';
import LogoIcon from '@/components/LogoIcon';
import TestModeNotice from '@/components/TestModeNotice';
import UserAvatar from '@/components/UserAvatar';

const TOP = [
  { href: '/', label: 'Início', icon: Home },
  { href: '/jogos', label: 'Jogos', icon: Gamepad2 },
  { href: '/como-funciona', label: 'Como Funciona', icon: Info },
  { href: '/suporte', label: 'Suporte', icon: Headphones },
];
const SIDE_MAIN = [
  { href: '/jogos', label: 'Catálogo', icon: Gamepad2, also: ['/'] },
  { href: '/minhas-filas', label: 'Minhas filas', icon: ListOrdered, auth: true },
  { href: '/sessoes', label: 'Sessões', icon: CirclePlay, auth: true },
];

function isActive(path: string, href: string, also: string[] = []) {
  if (also.includes(path)) return true;
  return href === '/' ? path === '/' : path === href || path.startsWith(href + '/');
}

export function Header({ onMenu, menuOpen }: { onMenu: () => void; menuOpen: boolean }) {
  const path = usePathname();
  const { me } = useAuth();
  return (
    <header className="topbar">
      <button className="icon-btn mobile-toggle" onClick={onMenu} aria-label={menuOpen ? 'Fechar menu' : 'Abrir menu'} aria-expanded={menuOpen} aria-controls="player-sidebar">
        {menuOpen ? <X size={20} /> : <Menu size={20} />}
      </button>
      <Link href="/" prefetch={false} className="logo" aria-label="timedefora — página inicial">
        <LogoIcon /><span className="logo-text">timedefora</span>
      </Link>
      <nav className="top-nav" aria-label="Navegação principal">
        {TOP.map((i) => (
          <Link key={i.href} href={i.href} prefetch={false} className={isActive(path, i.href) ? 'active' : ''} aria-current={isActive(path, i.href) ? 'page' : undefined}>
            <i.icon aria-hidden />{i.label}
          </Link>
        ))}
      </nav>
      <div className="account">
        {me ? (
          <>
            <Link href="/favoritos" prefetch={false} className="icon-btn" aria-label="Favoritos"><Heart size={18} /></Link>
            <Link href="/notificacoes" prefetch={false} className="icon-btn" aria-label={`Notificações (${me.unread_notifications} não lidas)`}>
              <Bell size={18} />{me.unread_notifications > 0 && <span className="badge-dot">{me.unread_notifications}</span>}
            </Link>
            <Link href="/perfil" prefetch={false} className="user-chip" title={me.username} aria-label={`Perfil de ${me.username}`}>
              <UserAvatar src={me.avatar_url} username={me.username} fullName={me.full_name} className="avatar" />
              <span>{me.username}</span>
            </Link>
          </>
        ) : (
          <>
            <Link href="/entrar" prefetch={false} className="btn-outline-dark"><UserRound size={19} aria-hidden />Entrar</Link>
            <Link href="/cadastrar" prefetch={false} className="btn-signup"><UserRoundPlus size={19} aria-hidden />Cadastrar</Link>
          </>
        )}
      </div>
    </header>
  );
}

const AVAILABLE = '/jogos?disponibilidade=available';

type SidebarProps = { open: boolean; collapsed: boolean; onToggle: () => void; onNavigate: () => void };

// useSearchParams exige Suspense nas páginas estáticas; até lá o menu aparece sem olhar o parâmetro.
export function Sidebar(props: SidebarProps) {
  return <Suspense fallback={<SideMenu {...props} available={false} />}><SideMenuFromAddress {...props} /></Suspense>;
}

function SideMenuFromAddress(props: SidebarProps) {
  return <SideMenu {...props} available={useSearchParams().get('disponibilidade') === 'available'} />;
}

const PORTAL_ICON = {
  owner: Monitor,
  dual: Monitor,
  streamer: Tag,
  cta: BadgeDollarSign,
} as const;

function SideMenu({ open, collapsed, onToggle, onNavigate, available }: SidebarProps & { available: boolean }) {
  const path = usePathname();
  const router = useRouter();
  const { me, loading, logout } = useAuth();
  const features = useFeatures();
  const touchDevice = useTouchDevice();
  const staff = isStaff(me);
  const superadmin = me?.roles.includes('superadmin') === true;
  const shouldProbeStreamer = Boolean(me && typeof me.is_streamer !== 'boolean' && !staff && me.email_verified);
  const streamerAccess = useStreamerAccess(shouldProbeStreamer);
  const isStreamer = typeof me?.is_streamer === 'boolean' ? me.is_streamer : Boolean(streamerAccess.linked);
  const portalEntry = me
    ? sidebarPortalEntry({
        roles: me.roles,
        isStreamer,
        staff,
        superadmin,
        streamerPending: shouldProbeStreamer && streamerAccess.loading,
      })
    : null;
  // No catálogo filtrado por disponibilidade, quem fica marcado é "Disponíveis", não "Catálogo".
  const onAvailable = available && path === '/jogos';
  const link = (i: { href: string; label: string; icon: typeof Home; also?: string[]; auth?: boolean }) => {
    const active = i.href === AVAILABLE ? onAvailable
      : !(i.href === '/jogos' && onAvailable) && isActive(path, i.href, i.also);
    const locked = Boolean(i.auth && !loading && !me);
    const ariaLabel = locked ? `${i.label}, requer login` : i.label;
    return (
      <Link key={i.href + i.label} href={i.href} prefetch={false} onClick={onNavigate} className={active ? 'active' : ''}
        aria-current={active ? 'page' : undefined} aria-label={ariaLabel} title={collapsed ? ariaLabel : undefined}>
        <i.icon aria-hidden /><span className="sidebar-label">{i.label}</span>
        {locked && <><span className="sr-only">, requer login</span><Lock className="side-lock" aria-hidden="true" /></>}
      </Link>
    );
  };
  return (
    <aside id="player-sidebar" className={`sidebar ${open ? 'open' : ''}`} aria-label="Menu do jogador">
      <nav id="player-sections" className="side-links">
        <div className="mobile-only">{TOP.filter((t) => t.href !== '/jogos').map(link)}{!me && link({ href: '/cadastrar', label: 'Cadastrar', icon: UserRoundPlus })}<div className="side-divider" /></div>
        {SIDE_MAIN.map(link)}
        {me && link({ href: AVAILABLE, label: 'Disponíveis', icon: Zap })}
        <div className="side-divider" />
        {link({ href: '/perfil', label: 'Perfil', icon: UserRound, auth: true })}
        {me && (
          <>
            {link({ href: '/pagamentos', label: 'Pagamentos', icon: Receipt })}
            {staff && link({ href: '/admin', label: 'Painel administrativo', icon: ShieldHalf })}
            {portalEntry && link({ ...portalEntry, icon: PORTAL_ICON[portalEntry.kind] })}
          </>
        )}
        <div className="side-bottom">
          <div className="side-divider" />
          {link({ href: '/configuracoes', label: 'Configurações', icon: Settings, auth: true })}
          {(features?.controls_menu_enabled || touchDevice) && link({ href: '/controles', label: 'Teclado e mouse', icon: Keyboard, auth: true })}
          {me && (
            <a href="#sair" aria-label="Sair" title={collapsed ? 'Sair' : undefined}
              onClick={async (e) => { e.preventDefault(); await logout(); onNavigate(); router.push('/'); }}>
              <LogOut aria-hidden /><span className="sidebar-label">Sair</span>
            </a>
          )}
        </div>
      </nav>
      <button className="btn sm sidebar-toggle sidebar-toggle-bottom" type="button" aria-controls="player-sections" aria-expanded={!collapsed}
        aria-label={collapsed ? 'Expandir menu principal' : 'Recolher menu principal'}
        title={collapsed ? 'Expandir menu principal' : 'Recolher menu principal'} onClick={onToggle}>
        {collapsed ? <PanelLeftOpen size={18} aria-hidden /> : <PanelLeftClose size={18} aria-hidden />}
      </button>
    </aside>
  );
}

function InstagramIcon() {
  return <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
    <rect x="3" y="3" width="18" height="18" rx="5" /><circle cx="12" cy="12" r="4" /><circle cx="17.5" cy="6.5" r="1" fill="currentColor" stroke="none" />
  </svg>;
}

export function Footer() {
  const features = useFeatures();
  const instagram = (features?.instagram_handle ?? '').replace(/^@/, '').trim();
  return (
    <>
      <footer className="footer">
        <span className="slogan">A locadora voltou. Agora na sua casa.</span>
        <div className="footer-items">
          <div className="footer-item pix"><Zap aria-hidden /><div><b>Pix</b><small>Pagamento instantâneo</small></div></div>
          {features?.card_payments_enabled === true && <div className="footer-item"><CreditCard aria-hidden /><div><b>Cartão</b><small>Crédito e débito</small></div></div>}
          <div className="footer-item"><ShieldCheck aria-hidden /><div><b>Segurança</b><small>Seus dados protegidos</small></div></div>
          <div className="footer-item"><Headphones aria-hidden /><div><b>Suporte</b><small>Atendimento por chamado</small></div></div>
          <div className="footer-item footer-devices">
            <span className="icons" aria-hidden><Monitor /><Tablet /><Smartphone /></span>
            <small>PC, controle<br />e celular</small>
          </div>
        </div>
      </footer>
      <div className="footer-legal">
        <Link href="/termos" prefetch={false}>Termos de uso</Link><Link href="/privacidade" prefetch={false}>Privacidade (LGPD)</Link>
        <Link href="/politica-cancelamento" prefetch={false}>Cancelamento e reembolso</Link>
        <Link href="/historico-termos" prefetch={false}>Histórico dos termos</Link><Link href="/alugue-seu-console" prefetch={false}>Alugue seu console</Link>
        <Link href="/parceiro-streamer" prefetch={false}>Seja parceiro streamer</Link>
        {instagram && <a className="footer-instagram" href={`https://instagram.com/${instagram}`} target="_blank" rel="noopener noreferrer"
          aria-label={`Instagram @${instagram}`}><InstagramIcon />@{instagram}</a>}
        <span>Horário de Brasília</span>
      </div>
    </>
  );
}

export default function AppShell({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const path = usePathname();
  const { me } = useAuth();
  // Card 655: menu apagado enquanto falta o aceite. Na tela de aceite a sessão já acabou.
  const locked = isRestricted(me && path === '/aceite-termos' ? { ...me, active_session: false } : me);
  useEffect(() => setOpen(false), [path]);
  useEffect(() => {
    if (!open) return;
    function onEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setOpen(false);
        document.querySelector<HTMLButtonElement>('.mobile-toggle')?.focus();
      }
    }
    window.addEventListener('keydown', onEscape);
    return () => window.removeEventListener('keydown', onEscape);
  }, [open]);
  return (
    <Toaster>
      <div className={locked ? 'terms-locked' : 'terms-open'}>
      <a href="#conteudo" className="skip-link">Pular para o conteúdo</a>
      <Header onMenu={() => setOpen(!open)} menuOpen={open} />
      <TestModeNotice />
      <div className={`shell${collapsed ? ' shell-sidebar-collapsed' : ''}`}>
        <Sidebar open={open} collapsed={collapsed} onToggle={() => setCollapsed((value) => !value)} onNavigate={() => setOpen(false)} />
        <div className="main">
          <main id="conteudo" tabIndex={-1} className={path === '/' ? 'content' : 'content pad'}>{children}</main>
          <Footer />
        </div>
      </div>
      </div>
    </Toaster>
  );
}

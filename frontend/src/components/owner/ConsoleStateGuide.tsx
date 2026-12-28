'use client';
import { useEffect, useState } from 'react';
import { Bell, Gamepad2, Home, Info, LayoutGrid, Moon, Newspaper, Search, Settings, ShoppingBag, Sparkles, Trophy, Users } from 'lucide-react';
import { ModalShell } from '@/components/ui';
import switchStyles from '@/app/configuracoes/settings.module.css';

/** Jogos fictícios só para a ilustração da tela inicial. */
const DEMO_GAMES = [
  { name: 'Gol de Placa 26', art: 'linear-gradient(140deg, #0f7a3d 0%, #13b45b 45%, #f7d046 100%)', glyph: '⚽' },
  { name: 'Sombra Fria', art: 'linear-gradient(150deg, #1b1f35 0%, #3a4466 55%, #d33a3a 100%)', glyph: '◢' },
  { name: 'Front 1944', art: 'linear-gradient(150deg, #3b2b1a 0%, #7d5a33 50%, #f39a3a 100%)', glyph: '✦' },
  { name: 'Neon Drift', art: 'linear-gradient(150deg, #071a3d 0%, #1a5bd6 55%, #38e6ff 100%)', glyph: '◆' },
];

function RestIllustration() {
  return <figure className="csg-scene csg-rest" aria-label="Ilustração: console em modo de repouso com a luz laranja acesa">
    <div className="csg-rest-title"><Moon size={30} aria-hidden /><span>zzz</span></div>
    <strong className="csg-rest-heading">Console em modo de repouso</strong>
    <small>Em espera e pronto para ser ligado pela internet.</small>
    <svg className="csg-console" viewBox="0 0 420 170" role="img" aria-hidden>
      <defs>
        <linearGradient id="csg-top" x1="0" x2="1"><stop offset="0" stopColor="#2a2840" /><stop offset="1" stopColor="#15141f" /></linearGradient>
        <linearGradient id="csg-front" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1d1c2b" /><stop offset="1" stopColor="#0b0b12" /></linearGradient>
        <radialGradient id="csg-glow" cx=".5" cy=".5" r=".5"><stop offset="0" stopColor="#ff9a2f" stopOpacity=".9" /><stop offset="1" stopColor="#ff7a00" stopOpacity="0" /></radialGradient>
      </defs>
      <ellipse cx="210" cy="150" rx="190" ry="14" fill="#7b3cff" opacity=".28" />
      <polygon points="60,40 360,40 400,92 20,92" fill="url(#csg-top)" />
      <polygon points="210,40 226,40 246,92 216,92" fill="#0b0a12" opacity=".7" />
      <polygon points="20,92 400,92 392,132 28,132" fill="url(#csg-front)" />
      <line x1="216" y1="92" x2="214" y2="132" stroke="#05050a" strokeWidth="3" />
      <ellipse cx="150" cy="112" rx="70" ry="9" fill="url(#csg-glow)" className="csg-pulse" />
      <rect x="96" y="110" width="104" height="4" rx="2" fill="#ffae4a" className="csg-pulse" />
      <text x="330" y="118" fill="#8a87a3" fontSize="11" fontFamily="inherit" letterSpacing="2">CONSOLE</text>
    </svg>
    <figcaption>Luz <b className="csg-orange">laranja</b> acesa = repouso. Luz apagada = desligado (o sistema não consegue ligar).</figcaption>
  </figure>;
}

function MenuIllustration() {
  return <figure className="csg-scene csg-menu" aria-label="Ilustração: tela inicial do console com Novidades selecionado">
    <div className="csg-topbar">
      <Gamepad2 size={18} aria-hidden /><Info size={16} aria-hidden />
      <span className="csg-friends"><Users size={15} aria-hidden /><i>3</i></span>
      <span className="csg-profile"><span className="csg-avatar">TF</span><span><b>Time de Fora</b><small><i /> Online</small></span></span>
      <Trophy size={15} aria-hidden /><span className="csg-clock">20:34</span>
    </div>
    <div className="csg-tiles">
      <div className="csg-tile csg-news"><Newspaper size={30} aria-hidden /><span>Novidades</span></div>
      <div className="csg-tile csg-store"><ShoppingBag size={24} aria-hidden /></div>
      {DEMO_GAMES.map((g) => <div key={g.name} className="csg-tile csg-game" style={{ background: g.art }}>
        <span className="csg-glyph" aria-hidden>{g.glyph}</span><b>{g.name}</b></div>)}
      <div className="csg-tile csg-library"><LayoutGrid size={22} aria-hidden /></div>
    </div>
    <div className="csg-feed-title"><b>Novidades</b><small>Atividades recentes da sua rede</small></div>
    <div className="csg-feed">
      <div><span className="csg-avatar sm">TF</span><p><b>Time de Fora</b> jogou {DEMO_GAMES[3].name}</p><i style={{ background: DEMO_GAMES[3].art }} /></div>
      <div><span className="csg-avatar sm alt">TF</span><p><b>Time de Fora</b> jogou {DEMO_GAMES[1].name}</p><i style={{ background: DEMO_GAMES[1].art }} /></div>
      <div><span className="csg-avatar sm"><Sparkles size={12} aria-hidden /></span><p><b>Time de Fora</b> ganhou um troféu em {DEMO_GAMES[0].name}</p><i style={{ background: DEMO_GAMES[0].art }} /></div>
    </div>
    <figcaption>O quadro <b>Novidades</b> (o primeiro à esquerda) selecionado e o perfil <b>Online</b>.</figcaption>
  </figure>;
}

function Ps5MenuIllustration() {
  return <figure className="csg-scene csg-menu csg-ps5" aria-label="Ilustração: tela inicial do PS5 na aba Jogos com Boas-vindas em destaque">
    <div className="csg-ps5-topbar">
      <div className="csg-ps5-nav" aria-label="Abas da tela inicial do PS5">
        <span className="csg-ps5-tab active">Jogos</span>
        <span className="csg-ps5-tab">Mídia</span>
      </div>
      <div className="csg-ps5-status">
        <Search size={14} aria-hidden />
        <Settings size={14} aria-hidden />
        <span className="csg-profile"><span className="csg-avatar">TF</span><span><b>Time de Fora</b><small><i /> Online</small></span></span>
        <span className="csg-clock">20:34</span>
      </div>
    </div>
    <div className="csg-ps5-tiles">
      <div className="csg-tile csg-welcome"><Home size={26} aria-hidden /><span>Boas-vindas</span></div>
      <div className="csg-tile csg-store"><ShoppingBag size={22} aria-hidden /></div>
      {DEMO_GAMES.map((g, i) => <div key={g.name} className={`csg-tile csg-game${i >= 2 ? ' csg-ps5-extra' : ''}`} style={{ background: g.art }}>
        <span className="csg-glyph" aria-hidden>{g.glyph}</span><b>{g.name}</b></div>)}
      <div className="csg-tile csg-library"><LayoutGrid size={20} aria-hidden /></div>
    </div>
    <div className="csg-feed-title"><b>Boas-vindas</b><small>Tela inicial na aba Jogos</small></div>
    <div className="csg-ps5-widgets">
      <div><span className="csg-ps5-whead"><Users size={13} aria-hidden /><b>Amigos</b></span><p>3 conectados agora</p><i style={{ background: DEMO_GAMES[3].art }} /></div>
      <div><span className="csg-ps5-whead"><Gamepad2 size={13} aria-hidden /><b>Último jogo</b></span><p>{DEMO_GAMES[0].name}</p><i style={{ background: DEMO_GAMES[0].art }} /></div>
      <div><span className="csg-ps5-whead"><Trophy size={13} aria-hidden /><b>Troféus</b></span><p>{DEMO_GAMES[1].name}</p><i style={{ background: DEMO_GAMES[1].art }} /></div>
    </div>
    <figcaption>A aba <b>Jogos</b> com o quadro <b>Boas-vindas</b> (o primeiro à esquerda) em destaque e o perfil <b>Online</b>.</figcaption>
  </figure>;
}

const REST_STEPS = [
  { title: 'Ative a Reprodução Remota', text: 'Configurações › Configurações da conexão de Reprodução Remota › marque “Ativar Reprodução Remota”.' },
  { title: 'Deixe o console ligar pela rede', text: 'Configurações › Configurações de economia de energia › Definir recursos disponíveis no modo de repouso › marque “Permanecer conectado à Internet” e “Ativar a ligação do sistema PS4 pela rede”.' },
  { title: 'Ative como seu PS4 principal', text: 'Configurações › Gerenciamento de conta › Ativar como seu PS4 principal › Ativar (com a conta PSN vinculada no cadastro).' },
  { title: 'Entre no modo de repouso', text: 'Segure o botão PS do controle › Energia › “Entrar no modo de repouso”. Espere a luz ficar laranja.' },
  { title: 'Não desligue da tomada', text: 'Nunca use “Desligar o PS4”: com o console desligado (luz apagada) o sistema não consegue acordá-lo.' },
];
const MENU_STEPS = [
  { title: 'Ligue e entre no perfil', text: 'Aperte o botão PS e escolha o perfil da conta PSN vinculada ao cadastro.' },
  { title: 'Deixe o perfil Online', text: 'Na tela inicial, abra o seu Perfil › Definir status online › Online. Não use “Aparecer offline”.' },
  { title: 'Abra o jogo uma vez', text: 'Abra o jogo cadastrado e feche (botão PS › segure Options › Fechar aplicativo). Ele passa a ser o primeiro da lista.' },
  { title: 'Selecione “Novidades”', text: 'Na tela inicial, aperte ← até o quadro Novidades (o primeiro à esquerda) ficar em destaque.' },
  { title: 'Deixe o controle parado', text: 'Não abra menus nem jogos: o sistema assume dali, abre o jogo do aluguel e confirma pelo próprio console.' },
];
const REST_STEPS_PS5 = [
  { title: 'Ative o Uso remoto', text: 'Configurações › Sistema › Uso remoto › marque “Habilitar Uso remoto”.' },
  { title: 'Deixe o console ligar pela rede', text: 'Configurações › Sistema › Economia de energia › Recursos disponíveis no modo de repouso › ative “Continuar conectado à Internet” e “Habilitar opção de ligar o PS5 a partir da rede”.' },
  { title: 'Ative o compartilhamento do console', text: 'Configurações › Usuários e contas › Outro › Compartilhamento do console e jogo offline › Habilitar (com a conta PSN vinculada no cadastro).' },
  { title: 'Entre no modo de repouso', text: 'Aperte o botão PS uma vez para abrir a Central de Controle › Energia › “Entrar no modo de repouso”. Espere a luz ficar laranja.' },
  { title: 'Não desligue da tomada', text: 'Nunca use “Desligar o PS5”: com o console desligado (luz apagada) o sistema não consegue acordá-lo.' },
];
const MENU_STEPS_PS5 = [
  { title: 'Ligue e entre no perfil', text: 'Ligue o PS5 e entre no perfil da conta PSN vinculada ao cadastro.' },
  { title: 'Deixe o perfil Online', text: 'Na tela inicial (aba Jogos), abra o seu Perfil no topo › Status online › Online. Não use “Aparecer offline”.' },
  { title: 'Abra o jogo uma vez', text: 'Abra o jogo cadastrado, volte à tela inicial (segure o botão PS enquanto o jogo estiver aberto) e aperte Options sobre o jogo › “Fechar jogo”. Ele passa a ser o primeiro da aba Jogos.' },
  { title: 'Selecione “Boas-vindas”', text: 'Já na tela inicial (aba Jogos), aperte ← até o quadro “Boas-vindas” (o primeiro à esquerda) ficar em destaque. Não aperte o botão PS estando na tela inicial, pois ele abre a Central de Controle.' },
  { title: 'Deixe o controle parado', text: 'Com a tela inicial limpa (sem a Central de Controle nem menus abertos), deixe o controle parado: o sistema assume dali, abre o jogo do aluguel e confirma pelo próprio console.' },
];

/** Confirmação "li e entendi como o console deve ficar", lembrada por console neste navegador (etapa Teste de conexão). */
export function useConsoleGuideAck(base: string) {
  const key = `timedefora:console-guide:${base}`;
  const [understood, setUnderstood] = useState(false);
  useEffect(() => {
    try { setUnderstood(window.localStorage.getItem(key) === '1'); } catch { /* armazenamento indisponível */ }
  }, [key]);
  function acknowledge(value: boolean) {
    setUnderstood(value);
    try { if (value) window.localStorage.setItem(key, '1'); else window.localStorage.removeItem(key); } catch { /* ignora */ }
  }
  return [understood, acknowledge] as const;
}

const DETECT_GUIDE_RESET_EVENT = 'timedefora:detect-guide-reset';
const AUTH_LOGOUT_EVENT = 'timedefora:auth-logout';

export type DetectGuideGame = {
  game_id: string;
  title_id?: string | null;
  title_name?: string | null;
  detected_at?: string | null;
  updated_at?: string | null;
};

type DetectGuideAckSnapshot = {
  gameIds: Set<string>;
  detected: Map<string, string>;
};

// Card 586: confirmação do "Detectar jogo" vive SOMENTE em memória (sobrevive à troca de abas
// do cadastro, mas nunca a recarregamento, nova aba ou logout).
const detectGuideMemory = new Map<string, DetectGuideAckSnapshot>();

function detectionState(game: DetectGuideGame): string {
  return `${game.title_id ?? ''}|${game.title_name ?? ''}|${game.detected_at ?? ''}`;
}

function buildDetectGuideSnapshot(games: DetectGuideGame[]): DetectGuideAckSnapshot {
  const gameIds = new Set<string>();
  const detected = new Map<string, string>();
  for (const g of games) {
    gameIds.add(g.game_id);
    detected.set(g.game_id, detectionState(g));
  }
  return { gameIds, detected };
}

/**
 * A confirmação só invalida nos dois casos pedidos:
 * (a) jogo novo adicionado (novo game_id que não existia na confirmação) ou
 * (b) jogo detectado alterado (mudança em title_id, title_name ou detected_at).
 * Mudanças em updated_at ou vencimento de período não invalidam.
 */
function isDetectGuideAckValid(snapshot: DetectGuideAckSnapshot, games: DetectGuideGame[]): boolean {
  for (const g of games) {
    if (!snapshot.gameIds.has(g.game_id)) return false;
    if (snapshot.detected.get(g.game_id) !== detectionState(g)) return false;
  }
  return true;
}

if (typeof window !== 'undefined') {
  window.addEventListener(AUTH_LOGOUT_EVENT, () => {
    detectGuideMemory.clear();
  });
}

/** Reinicia a liberação do "Detectar jogo" em memória para um console (exige novo "Entendi"). */
export function resetDetectGuideAck(base: string) {
  detectGuideMemory.delete(base);
  try { window.dispatchEvent(new CustomEvent(DETECT_GUIDE_RESET_EVENT, { detail: base })); } catch { /* ignora */ }
}

/**
 * Card 586: confirmação "Entendi" própria da etapa "Detectar jogo" (não herda do Teste de conexão),
 * guardada somente em memória (zera no reload, nova aba e logout) e reiniciada ao adicionar jogo
 * novo ou alterar o jogo detectado.
 */
export function useDetectGuideAck(base: string, games: DetectGuideGame[] | null) {
  const [, setVersion] = useState(0);
  useEffect(() => {
    const onReset = (event: Event) => {
      const detail = (event as CustomEvent<string>).detail;
      if (!detail || detail === base) setVersion((n) => n + 1);
    };
    const onLogout = () => {
      detectGuideMemory.clear();
      setVersion((n) => n + 1);
    };
    window.addEventListener(DETECT_GUIDE_RESET_EVENT, onReset);
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout);
    return () => {
      window.removeEventListener(DETECT_GUIDE_RESET_EVENT, onReset);
      window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout);
    };
  }, [base]);

  const snapshot = detectGuideMemory.get(base);
  let understood = false;
  if (snapshot && games) {
    if (isDetectGuideAckValid(snapshot, games)) {
      understood = true;
    } else {
      detectGuideMemory.delete(base);
    }
  }

  function acknowledge(value: boolean) {
    if (value && games) {
      detectGuideMemory.set(base, buildDetectGuideSnapshot(games));
    } else {
      detectGuideMemory.delete(base);
    }
    setVersion((n) => n + 1);
  }
  return [understood, acknowledge] as const;
}

/** Botão + janela que mostra como o console deve ficar (em repouso ou na tela inicial) e o passo a passo. */
export default function ConsoleStateGuide({ label = 'Como deixar o console', acknowledged, onAcknowledge, platformCode,
  intro = 'O sistema funciona com o console em uma destas duas situações. Escolha uma e siga o passo a passo.',
  confirmLabel = 'Entendi, reconhecer jogos' }: {
  label?: string; acknowledged?: boolean; onAcknowledge?: (value: boolean) => void; platformCode?: string;
  intro?: string; confirmLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<'rest' | 'menu'>('rest');
  const [checked, setChecked] = useState(false);
  const isPs5 = platformCode?.toUpperCase() === 'PS5';
  const menuName = isPs5 ? 'Boas-vindas' : 'Novidades';
  const steps = tab === 'rest'
    ? (isPs5 ? REST_STEPS_PS5 : REST_STEPS)
    : (isPs5 ? MENU_STEPS_PS5 : MENU_STEPS);
  function openGuide() {
    setChecked(false);
    setOpen(true);
  }
  function closeGuide() {
    setOpen(false);
    setChecked(false);
  }
  function confirmGuide() {
    if (!checked) return;
    onAcknowledge?.(true);
    closeGuide();
  }
  return <>
    <button type="button" className={`btn sm csg-trigger${acknowledged ? '' : ' pulse'}`} onClick={openGuide}><Bell size={14} aria-hidden /> {label}</button>
    {open && <ModalShell title="Como o console deve ficar" onClose={closeGuide} allowEscape>
      <div className="stack csg justify-text">
        <p className="small muted" style={{ margin: 0 }}>{intro}</p>
        <div className="csg-tabs" role="tablist">
          <button type="button" role="tab" aria-selected={tab === 'rest'} onClick={() => setTab('rest')}><Moon size={16} aria-hidden /> Em repouso <small>recomendado</small></button>
          <button type="button" role="tab" aria-selected={tab === 'menu'} onClick={() => setTab('menu')}>
            {isPs5 ? <Home size={16} aria-hidden /> : <Newspaper size={16} aria-hidden />} Menu “{menuName}”</button>
        </div>
        <div className="csg-body" key={`${tab}-${isPs5 ? 'ps5' : 'ps4'}`}>
          {tab === 'rest' ? <RestIllustration /> : isPs5 ? <Ps5MenuIllustration /> : <MenuIllustration />}
          <ol className="csg-steps">{steps.map((s, i) => <li key={s.title} style={{ animationDelay: `${i * 70}ms` }}>
            <span>{i + 1}</span><div><b>{s.title}</b><p>{s.text}</p></div></li>)}</ol>
        </div>
        {onAcknowledge && <div className="csg-confirm">
          <label className={`${switchStyles.switchRow} owner-switch-row`}>
            <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={checked}
              onChange={(e) => setChecked(e.target.checked)} />
            Li e entendi como o console deve ficar (em repouso ou no menu “{menuName}”)</label>
          <button type="button" className="btn primary" disabled={!checked} onClick={confirmGuide}>{confirmLabel}</button>
        </div>}
      </div>
    </ModalShell>}
  </>;
}

'use client';
import { Fragment, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import Link from 'next/link';
import { ChevronDown, RotateCcw, Save } from 'lucide-react';
import { toast } from '@/components/Toaster';
import { useConfirm } from '@/components/admin/common';
import { ApiError } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { ACTIONS, type Action, type Bindings, DEFAULT_KEYS, RESERVED, SESSION_SHORTCUTS, codeLabel, useBindings } from '@/lib/keymap';
import { Switch } from './ui';
import { MOUSE_SENSITIVITY_MAX, type MouseCurve, type MouseMode, readMousePrefs, saveMousePrefs } from '@/lib/input-state';
import styles from './KeyBindings.module.css';

/** Legenda das teclas do jogador (sala de espera e painel "Ver comandos" do jogo). */
export function KeyLegend({ bindings, compact = false }: { bindings: Bindings; compact?: boolean }) {
  const k = bindings.keys;
  const rows: [string[], string][] = [
    [[k.ls_up, k.ls_left, k.ls_down, k.ls_right].map(codeLabel), 'Analógico esquerdo (andar)'],
    [bindings.mouse_look ? ['Mouse'] : [k.rs_up, k.rs_left, k.rs_down, k.rs_right].map(codeLabel), 'Analógico direito (câmera)'],
    ...ACTIONS.filter((a) => !a.id.startsWith('ls_') && !a.id.startsWith('rs_') && !a.id.startsWith('dpad_'))
      .map((a) => [[codeLabel(k[a.id])], `${a.sym} ${a.label.split(' (')[0]}`] as [string[], string]),
    [[k.dpad_up, k.dpad_left, k.dpad_down, k.dpad_right].map(codeLabel), 'Direcional'],
  ];
  if (bindings.mouse_look) rows.splice(2, 0, [[codeLabel(k.rs_up), codeLabel(k.rs_left), codeLabel(k.rs_down), codeLabel(k.rs_right)], 'Câmera pelo teclado (alternativa)']);
  return (
    <div className={`keymap${compact ? ' compact' : ''}`}>
      {rows.map(([keys, action]) => <div key={action}><span className="row" style={{ gap: 4, flexWrap: 'wrap' }}>{keys.map((x, i) => <kbd key={i}>{x}</kbd>)}</span><span>{action}</span></div>)}
    </div>
  );
}

const COMPACT = '(max-width: 700px)';

// Dentro do grupo o nome não repete o título ("Direcional cima" vira "Cima"), para não quebrar a linha.
const shortLabel = (label: string) => {
  const rest = label.replace(/^(Direcional|Analógico (esq|dir)\. —) /, '');
  return rest.charAt(0).toUpperCase() + rest.slice(1);
};

function useCompact() {
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    const media = window.matchMedia(COMPACT);
    const update = () => setCompact(media.matches);
    update();
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  return compact;
}

/** Grupo de ajustes. No celular abre e fecha; no computador fica sempre aberto. */
function Group({ title, compact, open, onToggle, className = '', children }: { title: string; compact: boolean; open: boolean; onToggle: () => void; className?: string; children: ReactNode }) {
  const expanded = !compact || open;
  return (
    <div className={`kb-group ${className}`}>
      <h3 className={compact ? styles.groupTitle : undefined}>
        {compact ? <button type="button" className={styles.groupToggle} aria-expanded={expanded} onClick={onToggle}>{title}<ChevronDown size={18} aria-hidden /></button> : title}
      </h3>
      <div className={styles.groupBody} hidden={!expanded}>{children}</div>
    </div>
  );
}

/** Editor do mapeamento: clique na ação e pressione a tecla ou o botão do mouse. */
export default function KeyBindingsEditor() {
  const { bindings, loaded, save, reset } = useBindings();
  const [keys, setKeys] = useState<Record<Action, string>>(DEFAULT_KEYS);
  const [look, setLook] = useState(true);
  const [sens, setSens] = useState(1);
  const [stats, setStats] = useState(false);
  const [mouseMode, setMouseMode] = useState<MouseMode>(() => readMousePrefs());
  const [localSaved, setLocalSaved] = useState<boolean | null>(null);
  // Estes ajustes salvam na hora; a confirmação só diz que salvou depois de ler de volta.
  const changeMode = (patch: Partial<MouseMode>) => {
    const next = saveMousePrefs({ ...mouseMode, ...patch });
    setMouseMode(next);
    setLocalSaved(JSON.stringify(readMousePrefs()) === JSON.stringify(next));
  };
  const [listening, setListening] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const compact = useCompact();
  const [openGroups, setOpenGroups] = useState<string[]>([]);
  useEffect(() => { if (loaded) { setKeys(bindings.keys); setLook(bindings.mouse_look); setSens(bindings.mouse_sensitivity); setStats(bindings.show_stream_stats); } }, [loaded, bindings]);
  const dirty = useMemo(() => JSON.stringify([keys, look, sens, stats]) !==
    JSON.stringify([bindings.keys, bindings.mouse_look, bindings.mouse_sensitivity, bindings.show_stream_stats]), [keys, look, sens, stats, bindings]);

  const [confirm, confirmDialog] = useConfirm();
  // Mudança não salva: o navegador avisa ao fechar ou recarregar; nos links do site, a janela do próprio site.
  const ask = useRef(confirm);
  ask.current = confirm;
  useEffect(() => {
    if (!dirty) return;
    let leaving = false;
    const onUnload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    const onClick = (e: MouseEvent) => {
      const link = (e.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
      if (leaving || !link || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || link.target === '_blank') return;
      const href = link.getAttribute('href') || '';
      const url = new URL(link.href, window.location.href);
      if (url.origin !== window.location.origin || (href !== '#sair' && url.pathname === window.location.pathname)) return;
      e.preventDefault(); e.stopPropagation();
      void ask.current({ title: 'Sair sem salvar?', message: 'As mudanças nos controles ainda não foram salvas.', confirm: 'Sair sem salvar', danger: true, compact: true })
        .then((ok) => { if (ok) { leaving = true; window.removeEventListener('beforeunload', onUnload); link.click(); } });
    };
    window.addEventListener('beforeunload', onUnload);
    document.addEventListener('click', onClick, true);
    return () => { window.removeEventListener('beforeunload', onUnload); document.removeEventListener('click', onClick, true); };
  }, [dirty]);

  useEffect(() => {
    if (!listening) return;
    const assign = (code: string) => {
      if (RESERVED.has(code)) { toast('error', `${codeLabel(code)} é usada pelo navegador e não pode ser escolhida.`); return; }
      setKeys((prev) => {
        const next = { ...prev };
        const other = (Object.keys(next) as Action[]).find((a) => a !== listening && next[a] === code);
        if (other) {                                   // tecla já usada: troca as duas de lugar
          next[other] = prev[listening];
          toast('ok', `${codeLabel(code)} estava em "${ACTIONS.find((a) => a.id === other)?.label}"; as teclas foram trocadas.`);
        }
        next[listening] = code;
        return next;
      });
      setListening(null);
    };
    const onKey = (e: KeyboardEvent) => { e.preventDefault(); e.stopPropagation(); if (e.code === 'Escape') { setListening(null); return; } assign(e.code); };
    const onMouse = (e: MouseEvent) => { if ((e.target as HTMLElement)?.closest('.kb-cancel')) return; e.preventDefault(); assign(`Mouse${e.button}`); };
    const noMenu = (e: MouseEvent) => e.preventDefault();
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('mousedown', onMouse, true);
    window.addEventListener('contextmenu', noMenu, true);
    return () => { window.removeEventListener('keydown', onKey, true); window.removeEventListener('mousedown', onMouse, true); window.removeEventListener('contextmenu', noMenu, true); };
  }, [listening]);

  async function doSave() {
    setBusy(true);
    try { await save({ keys, mouse_look: look, mouse_sensitivity: sens, show_stream_stats: stats }); toast('ok', 'Controles salvos no seu perfil.'); }
    catch (e) { toast('error', e instanceof ApiError ? e.message : 'Não foi possível salvar.'); }
    setBusy(false);
  }
  async function doReset() {
    if (!await confirm({ title: 'Voltar ao padrão?', message: 'As teclas e a sensibilidade salvas no seu perfil serão apagadas. Os ajustes salvos neste navegador continuam.', confirm: 'Voltar ao padrão', danger: true, compact: true })) return;
    setBusy(true);
    try { await reset(); toast('ok', 'Controles voltaram ao padrão do site.'); } catch { toast('error', 'Não foi possível restaurar.'); }
    setBusy(false);
  }

  const groups = Array.from(new Set(ACTIONS.map((a) => a.group)));
  const group = (title: string) => ({
    title, compact, open: openGroups.includes(title),
    onToggle: () => setOpenGroups((list) => list.includes(title) ? list.filter((item) => item !== title) : [...list, title]),
  });
  return (
    <section className="card stack" id="controles">
      <div className="spread"><h2 style={{ margin: 0 }}>Mapeamento dos controles</h2>
        {bindings.custom ? <span className="pill purple">personalizado</span> : <span className="pill">padrão do site</span>}</div>
      <p className={styles.notice}>Vale para teclado e mouse no computador. No celular, a única opção é como apertar L3 e R3; com controle, não é preciso configurar nada.</p>
      <p className="small muted" style={{ margin: 0 }}>Clique numa ação e pressione a tecla (ou o botão do mouse) que quer usar. Se a tecla já estiver em outra ação, as duas trocam de lugar.
        Vale para todas as suas sessões. LS é o analógico esquerdo e RS o direito; a seta indica a direção.</p>
      {!loaded ? <div className="skeleton" style={{ height: 160 }} /> : (
        <div className={`kb-groups ${styles.groups}`}>
          {groups.map((g) => (
            <Fragment key={g}>
              <Group {...group(g)}>
                {g === 'Gatilhos' && <p className="small dim" style={{ margin: 0 }}>L3 e R3 são o clique de apertar os analógicos (esquerdo e direito). No celular, use dois toques no analógico ou os botões L3 e R3 (opção do controle na tela).</p>}
                {ACTIONS.filter((a) => a.group === g).map((a) => (
                  <div key={a.id} className="kb-row">
                    <span>{a.sym !== a.label && <><b className="kb-sym" data-action={a.id} aria-hidden>{a.sym}</b> </>}{shortLabel(a.label)}</span>
                    <button type="button" className={`btn sm kb-key${listening === a.id ? ' listening' : ''}${keys[a.id] !== DEFAULT_KEYS[a.id] ? ' changed' : ''}`}
                      onClick={() => setListening(listening === a.id ? null : a.id)} aria-label={`${a.label}: ${codeLabel(keys[a.id])}. Clique para trocar.`}>
                      {listening === a.id ? 'Pressione…' : codeLabel(keys[a.id])}</button>
                  </div>))}
              </Group>
              {g === 'Analógico direito (câmera)' && <Group {...group('Durante a partida')} className={styles.during}>
                <Switch label="Exibir FPS e latência na tela" checked={stats} onChange={setStats} />
                <h4 className={styles.sub}>Atalhos fixos</h4>
                <div className="kb-row"><span>Ligar/desligar o som</span><span className="row" style={{ gap: 4 }}><kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.audio}</kbd></span></div>
                <div className="kb-row"><span>Tela cheia</span><span className="row" style={{ gap: 4 }}><kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.fullscreen}</kbd></span></div>
                <div className="kb-row"><span>Indicador de rede (Wi-Fi)</span><span className="row" style={{ gap: 4 }}><kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.quality}</kbd></span></div>
              </Group>}
              {g === 'Analógico direito (câmera)' && (
                <Group {...group('Mouse (câmera)')} className={styles.mouse}>
                  <div className={styles.mouseCol}>
                  <Switch label="Mover o mouse controla a câmera (analógico direito)" checked={look} onChange={setLook} />
                  <h4 className={styles.sub}>Sensibilidade e resposta</h4>
                  <label className="small" style={{ display: 'grid', gap: 4 }}><span>Sensibilidade: <b>{sens.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}×</b></span>
                    <input type="range" className={styles.range} style={{ '--p': (sens - 0.1) / (MOUSE_SENSITIVITY_MAX - 0.1) } as CSSProperties} min={0.1} max={MOUSE_SENSITIVITY_MAX} step={0.1} value={sens} disabled={!look} onChange={(e) => setSens(Number(e.target.value))} /></label>
                  <p className="small dim" style={{ margin: 0 }}>Na partida, clique na imagem do jogo para o mouse “prender” na tela; Esc solta.</p>
                  </div>
                  <div className={styles.mouseCol}>
                  <h4 className={styles.sub}>Salvo neste navegador</h4>
                  <p className="small dim" style={{ margin: 0 }}>Estes três ajustes salvam na hora e valem só neste navegador. O restante salva em “Salvar controles”.</p>
                  <label className="field"><span>Resposta do mouse (curva)</span>
                    <select value={mouseMode.curve} disabled={!look} onChange={(e) => changeMode({ curve: e.target.value as MouseCurve })} aria-label="Curva de resposta do mouse">
                      <option value="padrao">Padrão</option><option value="precisao">Precisão (mira fina)</option><option value="rapida">Rápida (giros largos)</option></select></label>
                  <p className="small dim" style={{ margin: 0 }}>Zona morta é o começo do movimento que o jogo ignora: aumente se a câmera não reagir a movimentos leves.</p>
                  <label className="small" style={{ display: 'grid', gap: 4 }}><span>Zona morta do jogo (compensação): <b>{mouseMode.deadzone.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</b></span>
                    <input type="range" className={styles.range} style={{ '--p': mouseMode.deadzone / .25 } as CSSProperties} min={0} max={0.25} step={0.01} value={mouseMode.deadzone} disabled={!look} onChange={(e) => changeMode({ deadzone: Number(e.target.value) })} /></label>
                  <Switch label="Arraste até a borda e a câmera continua girando" checked={mouseMode.continuous} onChange={(v) => changeMode({ continuous: v })} />
                  <p className="small dim" style={{ margin: 0 }}>Para parar ou recentrar o giro, mova o mouse para o lado oposto; Esc também zera.</p>
                  <p className={styles.saved} role="status">{localSaved === null ? '' : localSaved ? 'Guardado neste navegador.' : 'Não foi possível guardar neste navegador.'}</p>
                  </div>
                </Group>)}
            </Fragment>))}
        </div>)}
      {listening && <div className={styles.listenBar}><p role="status">Pressione a nova tecla para <b>{ACTIONS.find((a) => a.id === listening)?.label}</b> (Esc cancela).</p>
        <button type="button" className="btn kb-cancel" onClick={() => setListening(null)}>Cancelar</button></div>}
      <div className={`row ${styles.actions}`} data-dirty={dirty}>
        <button className="btn primary" disabled={busy || !dirty} onClick={doSave}><Save size={16} aria-hidden />Salvar controles</button>
        <button className="btn" disabled={busy || !bindings.custom} onClick={doReset}><RotateCcw size={16} aria-hidden />Voltar ao padrão</button>
      </div>
      {confirmDialog}
    </section>
  );
}

export function CustomizeLink() {
  const features = useFeatures();
  return features?.controls_menu_enabled ? <Link className="link-purple small" href="/controles">Personalizar teclas</Link> : null;
}

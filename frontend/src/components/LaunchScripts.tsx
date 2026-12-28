'use client';
import { notifyDetectionChanged } from '@/lib/detectionRefresh';

import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowDown, ArrowUp, Camera, CircleHelp, CheckCircle2, FlaskConical, Gamepad2, Lock, Plus, Save, Trash2, UserRound, Wand2, X } from 'lucide-react';
import { Alert, ErrorBox, Field, Loading, ModalShell, StatusPill } from '@/components/ui';
import ConsoleStateGuide, { detectGuideSignature, useDetectGuideAck } from '@/components/owner/ConsoleStateGuide';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { del, get, patch, post, put } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useAction } from '@/components/admin/common';
import { BusyButton } from '@/components/busy/Busy';
import StepWindow, { formatElapsed, type StepKind } from '@/components/steps/StepWindow';
import { useAuth } from '@/lib/auth';
import { canPublishDetectedGame, canStaffPublishGames, unpublishedGameNotice, unpublishedToastKey } from '@/lib/consoleMethods';
import { toast } from '@/components/Toaster';
import { cachedGameStatus, loadGameStatus, rememberGameStatus } from '@/lib/gameStatusCache';
import { recognizeGames, type RecognitionProgress } from '@/lib/recognizeGames';
// MEL-0058: reconhecimento em lote pausado por decisão do dono até a correção ser validada no console.
const RECOGNIZE_ALL_PAUSED = true;

type RefImage = { png: string; width: number };
type GameScript = { game_id: string; title: string; slug: string; game_status?: string | null; steps: string[]; images: Record<string, RefImage>; updated_at: string | null;
  title_id: string | null; title_name: string | null; settle_seconds: number | null; evidence_png: string | null; detected_at: string | null;
  detection_submitted_at?: string | null; detection_approved_at?: string | null; detection_notes?: string | null };
type ScriptList = { console: { id: string; name: string; platform_code: string }; games: GameScript[]; agent_ready: boolean; buttons: string[];
  psn_online_id: string | null };
type AgentResult = { ok: boolean; message: string; state: string | null; data: Record<string, unknown> };

const BUTTON_LABEL: Record<string, string> = {
  cross: '✕ (X)', circle: '○ (Bola)', square: '□ (Quadrado)', triangle: '△ (Triângulo)', ps: 'PS', options: 'Options', share: 'Share',
  touchpad: 'Touchpad', l1: 'L1', r1: 'R1', l2: 'L2', r2: 'R2', l3: 'L3', r3: 'R3',
  dpad_up: '↑ Cima', dpad_down: '↓ Baixo', dpad_left: '← Esquerda', dpad_right: '→ Direita',
};
const BUTTONS = Object.keys(BUTTON_LABEL);

/** Um passo do roteiro em campos editáveis (o servidor e o agente usam o texto "tipo:valor:…"). */
type Kind = 'boot' | 'wait_app' | 'press' | 'wait' | 'hold' | 'wait_text' | 'wait_image' | 'press_until_text' | 'press_until_image' | 'press_if_text' | 'press_if_image';
type Step = { kind: Kind; button: string; seconds: string; max: string; target: string };
const KINDS: { kind: Kind; label: string; help: string }[] = [
  { kind: 'wait_app', label: 'Confirmar jogo aberto pelo sistema (rede local)', help: 'O console informa o jogo aberto: código CUSA ou nome. Mais confiável que imagem; se não confirmar no prazo, a preparação falha.' },
  { kind: 'press', label: 'Apertar botão', help: 'Um toque no botão.' },
  { kind: 'wait', label: 'Esperar', help: 'Pausa fixa, em segundos.' },
  { kind: 'hold', label: 'Segurar botão', help: 'Mantém o botão apertado pelos segundos informados.' },
  { kind: 'press_if_image', label: 'Apertar se o elemento aparecer', help: 'Ex.: tela "Seja bem-vindo" ou seleção de usuário: só aperta se o recorte estiver na tela.' },
  { kind: 'press_until_image', label: 'Apertar até o elemento aparecer', help: 'Navega (ex.: → Direita) até o ícone do jogo, selecionado, aparecer na tela.' },
  { kind: 'wait_image', label: 'Esperar o elemento aparecer', help: 'Confirma que está no jogo certo (logo ou menu do jogo). Se não aparecer no prazo, a preparação falha.' },
  { kind: 'press_if_text', label: 'Apertar se o texto aparecer (OCR)', help: 'Leitura de texto: menos confiável que o elemento; use só como apoio.' },
  { kind: 'press_until_text', label: 'Apertar até o texto aparecer (OCR)', help: 'Leitura de texto: menos confiável que o elemento; use só como apoio.' },
  { kind: 'wait_text', label: 'Esperar o texto aparecer (OCR)', help: 'Leitura de texto: menos confiável que o elemento; use só como apoio.' },
];
/** Passo de roteiro antigo: o servidor e o agente ainda aceitam, mas não se cria um novo pela tela. */
const BOOT_KIND = { kind: 'boot' as const, label: 'Abrir jogo pelo código (passo antigo)', help: 'O PS4 abre o jogo pelo código (ex.: CUSA05904), pela rede local. Exige agente registrado com PIN.' };
/** Recortes que o modelo PS4 usa (o proprietário captura cada um na tela do console). */
const TEMPLATE_IMAGES: [string, string][] = [
  ['boas-vindas', 'tela "Seja bem-vindo" / seleção de usuário (ex.: o seu avatar)'],
  ['icone-jogo', 'ícone do jogo selecionado na tela inicial, incluindo o nome que só aparece quando ele está selecionado'],
  ['jogo-aberto', 'logo ou menu do jogo já aberto'],
];

function parse(raw: string): Step {
  const parts = raw.split(':');
  const base: Step = { kind: 'press', button: 'cross', seconds: '2', max: '15', target: '' };
  const head = parts[0];
  if (head === 'boot') return { ...base, kind: 'boot', target: parts.slice(1).join(':') };
  if (head === 'wait_app') return { ...base, kind: 'wait_app', seconds: parts[1] ?? '90', target: parts.slice(2).join(':') };
  if (head === 'wait') return { ...base, kind: 'wait', seconds: parts[1] ?? '2' };
  if (head === 'hold') return { ...base, kind: 'hold', button: parts[1] ?? 'cross', seconds: parts[2] ?? '1' };
  if (head === 'wait_text' || head === 'wait_image') return { ...base, kind: head, seconds: parts[1] ?? '30', target: parts.slice(2).join(':') };
  if (head === 'press_until_text' || head === 'press_until_image')
    return { ...base, kind: head, button: parts[1] ?? 'dpad_right', max: parts[2] ?? '15', target: parts.slice(3).join(':') };
  if (head === 'press_if_text' || head === 'press_if_image') return { ...base, kind: head, button: parts[1] ?? 'cross', target: parts.slice(2).join(':') };
  return { ...base, button: head };
}

function format(s: Step): string {
  switch (s.kind) {
    case 'boot': return `boot:${s.target.trim().toUpperCase()}`;
    case 'wait_app': return `wait_app:${s.seconds}:${s.target}`;
    case 'press': return s.button;
    case 'wait': return `wait:${s.seconds}`;
    case 'hold': return `hold:${s.button}:${s.seconds}`;
    case 'wait_text': case 'wait_image': return `${s.kind}:${s.seconds}:${s.target}`;
    case 'press_until_text': case 'press_until_image': return `${s.kind}:${s.button}:${s.max}:${s.target}`;
    default: return `${s.kind}:${s.button}:${s.target}`;
  }
}

/** Modelo para PS4 por elementos: passa da tela de boas-vindas/usuário, vai ao início, navega até o ícone do jogo e confirma. */
function ps4Template(): string[] {
  return ['ps', 'wait:4', 'press_if_image:cross:boas-vindas', 'wait:5', 'ps', 'wait:3',
    'press_until_image:dpad_right:20:icone-jogo', 'cross', 'wait_image:90:jogo-aberto'];
}

type Shot = { png: string; width: number; height: number; text: string[]; ocr_error: string | null;
  running_app?: { title_id: string; name: string } | null };

function SnapshotCropper({ shot, onCancel, onSave, onUseText }: {
  shot: Shot;
  onCancel: () => void; onSave: (name: string, image: RefImage) => void; onUseText: (text: string) => void;
}) {
  const img = useRef<HTMLImageElement>(null);
  const [box, setBox] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const start = useRef<{ x: number; y: number } | null>(null);
  const [name, setName] = useState('');
  const point = (e: React.PointerEvent) => {
    const r = img.current!.getBoundingClientRect();
    return { x: Math.max(0, Math.min(r.width, e.clientX - r.left)), y: Math.max(0, Math.min(r.height, e.clientY - r.top)) };
  };
  function crop() {
    const el = img.current;
    if (!el || !box || box.w < 6 || box.h < 6) return;
    const k = el.naturalWidth / el.getBoundingClientRect().width;
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(box.w * k); canvas.height = Math.round(box.h * k);
    canvas.getContext('2d')!.drawImage(el, box.x * k, box.y * k, canvas.width, canvas.height, 0, 0, canvas.width, canvas.height);
    onSave(name, { png: canvas.toDataURL('image/png').split(',')[1], width: el.naturalWidth });
  }
  return <div className="card stack launch-snapshot">
    <div className="spread"><strong>Tela atual do console</strong><button className="btn sm" onClick={onCancel}><X size={15} aria-hidden /> Fechar</button></div>
    <p className="small muted" style={{ margin: 0 }}>Arraste sobre a imagem para recortar um elemento que identifica a tela (logo do jogo, menu, ícone).
      Prefira algo que não muda entre uma abertura e outra.</p>
    <div className="launch-snapshot-frame"
      onPointerDown={(e) => { (e.target as HTMLElement).setPointerCapture?.(e.pointerId); start.current = point(e); setBox(null); }}
      onPointerMove={(e) => {
        if (!start.current) return;
        const p = point(e), s = start.current;
        setBox({ x: Math.min(s.x, p.x), y: Math.min(s.y, p.y), w: Math.abs(p.x - s.x), h: Math.abs(p.y - s.y) });
      }}
      onPointerUp={() => { start.current = null; }}>
      <img ref={img} src={`data:image/png;base64,${shot.png}`} alt="Tela atual do console" draggable={false} />
      {box && <span className="launch-snapshot-box" style={{ left: box.x, top: box.y, width: box.w, height: box.h }} />}
    </div>
    <div className="row">
      <Field label="Nome do recorte" help="Nome curto do pedaço de tela salvo."><input value={name} maxLength={40} placeholder="ex.: menu-jogo"
        onChange={(e) => setName(e.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, '-'))} /></Field>
      <button className="btn primary" disabled={!box || box.w < 6 || box.h < 6 || !/^[a-z0-9][a-z0-9_-]*$/.test(name)} onClick={crop}>Salvar recorte</button>
    </div>
    {shot.running_app !== undefined && <div className="small">
      <strong>Jogo aberto segundo o console: </strong>{shot.running_app === null ? 'não informado (console fora da rede local do agente)'
        : shot.running_app.title_id ? `${shot.running_app.name} (${shot.running_app.title_id})` : 'nenhum (tela inicial)'}</div>}
    <div className="stack small">
      <strong>Textos lidos na tela (OCR, apoio)</strong>
      {shot.ocr_error ? <Alert kind="warn">{shot.ocr_error}</Alert> : shot.text.length === 0 ? <span className="muted">Nenhum texto reconhecido.</span>
        : <div className="row launch-ocr">{shot.text.map((t, i) => <button key={`${t}-${i}`} className="btn sm" title="Adicionar passo que espera este texto"
          onClick={() => onUseText(t)}>{t}</button>)}</div>}
    </div>
  </div>;
}

function Editor({ base, game, buttons, onSaved, onClose }: {
  base: string; game: GameScript; buttons: string[]; onSaved: () => Promise<void>; onClose: () => void;
}) {
  const [steps, setSteps] = useState<Step[]>(() => game.steps.map(parse));
  const [images, setImages] = useState<Record<string, RefImage>>(game.images);
  const [raw, setRaw] = useState<string | null>(null);
  const [shot, setShot] = useState<Shot>();

  const [test, setTest] = useState<AgentResult>();
  const { busy, msg, run } = useAction();
  const [sending, setSending] = useState('');   // só o botão da ação em andamento gira
  const act = (key: string, request: () => Promise<void>, ok?: string) => run(async () => {
    setSending(key);
    try { await request(); } finally { setSending(''); }
  }, ok);
  const list = raw !== null ? raw.split('\n').map((l) => l.trim()).filter(Boolean) : steps.map(format);
  const knownButtons = buttons.length ? buttons : BUTTONS;
  const polling = test?.state === 'connecting';
  useEffect(() => {
    if (!polling) return;
    const timer = window.setInterval(() => {
      get<AgentResult>(`${base}/launch-test`).then(setTest).catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [polling, base]);

  const update = (i: number, patch: Partial<Step>) => setSteps((all) => all.map((s, j) => j === i ? { ...s, ...patch } : s));
  const move = (i: number, d: number) => setSteps((all) => {
    const next = [...all]; const [item] = next.splice(i, 1); next.splice(i + d, 0, item); return next;
  });
  const applyRaw = () => { if (raw !== null) { setSteps(list.map(parse)); setRaw(null); } };
  const body = () => ({ steps: list, images });

  return <div className="card stack launch-editor">
    <div className="spread"><h3 style={{ margin: 0 }}>Roteiro avançado de “{game.title}”</h3>
      <button className="btn sm" onClick={onClose}><X size={15} aria-hidden /> Fechar</button></div>
    {msg}
    <p className="small muted" style={{ margin: 0 }}>Só para jogos com abertura especial. Com o jogo reconhecido, o sistema abre e confirma o jogo
      sozinho e este roteiro não é usado. Sem o jogo reconhecido, o agente executa estes passos em ordem; use os de <b>elemento</b>
      (recortes da tela) para conferir onde está.</p>
    <div className="row">
      <button className="btn sm" onClick={() => { setRaw(null); setSteps(ps4Template().map(parse)); }}><Wand2 size={15} aria-hidden /> Usar modelo por elementos</button>
      <button className="btn sm" onClick={() => raw === null ? setRaw(steps.map(format).join('\n')) : applyRaw()}>
        {raw === null ? 'Editar como texto' : 'Voltar aos campos'}</button>
    </div>
    {(() => {
      const needed = TEMPLATE_IMAGES.filter(([n]) => list.some((s) => s.endsWith(`:${n}`)) && !images[n]);
      return needed.length > 0 && <Alert kind="warn"><div>Capture estes elementos na tela do console (botão “Capturar tela do console”) com o nome indicado:
        <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{needed.map(([n, d]) => <li key={n}><b>{n}</b> — {d}</li>)}</ul></div></Alert>;
    })()}
    {raw !== null ? <Field label="Passos (um por linha)" hint="Formatos: cross · wait:3 · hold:ps:2 · wait_text:30:Texto · press_until_text:dpad_right:20:Nome do jogo · press_if_text:cross:Seja bem-vindo · wait_image:60:recorte">
      <textarea rows={Math.max(8, list.length + 2)} value={raw} onChange={(e) => setRaw(e.target.value)} spellCheck={false} />
    </Field> : <ol className="launch-steps">
      {steps.map((s, i) => {
        const kinds = s.kind === 'boot' ? [BOOT_KIND, ...KINDS] : KINDS;
        const info = kinds.find((k) => k.kind === s.kind)!;
        const usesButton = !['wait', 'wait_text', 'wait_image', 'boot', 'wait_app'].includes(s.kind);
        const isImage = s.kind.endsWith('_image');
        const isText = s.kind.endsWith('_text');
        return <li key={i} className="launch-step">
          <div className="launch-step-fields">
            <select aria-label={`Tipo do passo ${i + 1}`} value={s.kind} onChange={(e) => update(i, { kind: e.target.value as Kind })}>
              {kinds.map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}
            </select>
            {s.kind === 'boot' && <input aria-label="Código do jogo" placeholder="CUSA05904" value={s.target} maxLength={9}
              onChange={(e) => update(i, { target: e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '') })} />}
            {s.kind === 'wait_app' && <input aria-label="Código ou nome do jogo" placeholder="CUSA05904 ou nome do jogo" value={s.target} maxLength={80}
              onChange={(e) => update(i, { target: e.target.value })} />}
            {usesButton && <select aria-label="Botão" value={s.button} onChange={(e) => update(i, { button: e.target.value })}>
              {knownButtons.map((b) => <option key={b} value={b}>{BUTTON_LABEL[b] ?? b}</option>)}</select>}
            {['wait', 'hold', 'wait_text', 'wait_image', 'wait_app'].includes(s.kind) && <label className="launch-inline">
              <input type="number" min={0.5} max={180} step={0.5} value={s.seconds} onChange={(e) => update(i, { seconds: e.target.value })} /> s</label>}
            {s.kind.startsWith('press_until') && <label className="launch-inline">até
              <input type="number" min={1} max={60} value={s.max} onChange={(e) => update(i, { max: e.target.value })} /> toques</label>}
            {isText && <input aria-label="Texto na tela" placeholder="Texto que aparece na tela" value={s.target} maxLength={80}
              onChange={(e) => update(i, { target: e.target.value.replace(/\n/g, ' ') })} />}
            {isImage && <select aria-label="Imagem de referência" value={s.target} onChange={(e) => update(i, { target: e.target.value })}>
              <option value="">Escolha o recorte</option>
              {Object.keys(images).map((n) => <option key={n} value={n}>{n}</option>)}</select>}
          </div>
          <div className="row launch-step-actions">
            <button className="btn sm" aria-label="Subir passo" disabled={i === 0} onClick={() => move(i, -1)}><ArrowUp size={14} aria-hidden /></button>
            <button className="btn sm" aria-label="Descer passo" disabled={i === steps.length - 1} onClick={() => move(i, 1)}><ArrowDown size={14} aria-hidden /></button>
            <button className="btn sm danger" aria-label="Remover passo" onClick={() => setSteps((all) => all.filter((_, j) => j !== i))}><Trash2 size={14} aria-hidden /></button>
          </div>
          <small className="muted">{info.help}</small>
        </li>;
      })}
      <li><button className="btn sm" onClick={() => setSteps((all) => [...all, parse('cross')])}><Plus size={15} aria-hidden /> Adicionar passo</button></li>
    </ol>}

    <div className="stack">
      <div className="spread"><strong>Elementos da tela (recortes)</strong>
        <BusyButton key="screen" busy={sending === 'screen'} busyLabel="Capturando…" className="btn sm" disabled={busy} onClick={() => void act('screen', async () => {
          const r = await post<AgentResult>(`${base}/screen`);
          if (!r.ok) throw new Error(r.message);
          setShot(r.data as Shot);

        })}><Camera size={15} aria-hidden /> Capturar tela do console</BusyButton></div>
      {Object.keys(images).length === 0 ? <p className="small muted" style={{ margin: 0 }}>Nenhuma. Abra o jogo no console, capture a tela e recorte um elemento do jogo para confirmar que ele abriu.</p>
        : <div className="launch-images">{Object.entries(images).map(([n, im]) => <figure key={n}>
          <img src={`data:image/png;base64,${im.png}`} alt={`Recorte ${n}`} />
          <figcaption>{n} <button className="btn sm danger" aria-label={`Remover ${n}`} onClick={() => setImages((all) => {
            const next = { ...all }; delete next[n]; return next;
          })}><Trash2 size={13} aria-hidden /></button></figcaption></figure>)}</div>}
      {shot && <SnapshotCropper shot={shot} onCancel={() => setShot(undefined)}
        onUseText={(t) => { applyRaw(); setSteps((all) => [...all, { ...parse('cross'), kind: 'wait_text', seconds: '30', target: t }]); }}
        onSave={(n, im) => { setImages((all) => ({ ...all, [n]: im })); setShot(undefined); }} />}
    </div>

    {test && <Alert kind={test.ok ? 'ok' : polling ? 'info' : 'error'}>{test.message}</Alert>}
    <div className="row">
      <BusyButton key="save" busy={sending === 'save'} busyLabel="Salvando…" className="btn primary" disabled={busy} onClick={() => void act('save', async () => {
        await put(`${base}/launch-scripts/${game.game_id}`, body()); await onSaved();
      }, 'Roteiro salvo. Ele será usado nas próximas preparações deste console.')}><Save size={16} aria-hidden /> Salvar roteiro</BusyButton>
      <BusyButton key="test" busy={sending === 'test'} busyLabel="Testando…" className="btn" disabled={busy || polling || list.length === 0} onClick={() => void act('test', async () => {
        setTest(await post<AgentResult>(`${base}/launch-scripts/${game.game_id}/test`, body()));
      })}><FlaskConical size={16} aria-hidden /> {polling ? 'Testando…' : 'Testar no console'}</BusyButton>
      {game.steps.length > 0 && <BusyButton key="delete" busy={sending === 'delete'} busyLabel="Excluindo…" className="btn danger" disabled={busy} onClick={() => void act('delete', async () => {
        await del(`${base}/launch-scripts/${game.game_id}`); await onSaved(); onClose();
      }, 'Roteiro excluído.')}>Excluir roteiro</BusyButton>}
    </div>
  </div>;
}

/** Abertura automática de um jogo: reconhecer o código do jogo no console, confirmar e testar. */
type Seen = { title_id: string; title_name: string };
type JobData = { title_id?: string; title_name?: string; path?: string; tile?: number; seen?: Seen[]; screenshot?: string; step?: string };
const PATH_LABEL: Record<string, string> = { 'perfil+menu': 'tela de boas-vindas → perfil → menu → jogo', menu: 'menu do console → jogo',
  'já aberto': 'o jogo já estava aberto', 'outro jogo fechado': 'outro jogo estava aberto: fechou e abriu o certo' };

const STAGES: { id: string; label: string; match: RegExp; help: string }[] = [
  { id: 'connect', label: 'Conectar ao console (acorda se estiver em repouso)', match: /conectando|imagem do console|procurando o console|acordando|verificando|iniciando/i, help: 'Pode demorar se o console estiver em repouso.' },
  { id: 'state', label: 'Ler o estado do console', match: /lendo o estado/i, help: 'Vendo qual tela está aberta.' },
  { id: 'profile', label: 'Tela de boas-vindas: PS e ✕ no perfil', match: /selecionando o perfil/i, help: 'Entrando no perfil vinculado.' },
  { id: 'menu', label: 'Procurar o jogo pelo nome no menu do console', match: /pelo nome|abrindo o jogo pelo menu|abrindo ".*"|ler o código|não é um jogo/i, help: 'Abre os últimos jogos do menu, um por vez.' },
  { id: 'confirm', label: 'Confirmar o código do jogo pelo console', match: /aguardando o console abrir|jogo aberto|já aberto|conferindo|fechando/i, help: 'O console informa o código do jogo aberto.' },
  { id: 'evidence', label: 'Tirar o print para a equipe', match: /print/i, help: 'Guardando a imagem para conferência.' },
];

/** Espera antes do aviso de demora (decisão do dono): 3 min na conexão (fala com o console pela PSN), 90 s nas demais. */
const SLOW_CONNECT_MS = 180_000;
const SLOW_STAGE_MS = 90_000;
const STAGE_KIND: Record<string, StepKind> = { 'Concluído': 'ok', 'Não necessário': 'ok', 'Em execução': 'run', Falhou: 'fail', 'Na fila': 'wait' };

type Job = { kind: 'detect' | 'test'; result: AgentResult; started: number; finished?: number; saved?: Seen; log: { at: string; text: string }[] };

/** Janela do Reconhecer/Testar na mesma moldura do diagnóstico (card 519). */
function OpeningProgress({ job, title, platform, staff, published, mayPublish, busy, sending, locked, waitSeconds, onConfirm, onRetry, onClose }: {
  job: Job; title: string; platform: string; staff: boolean;
  /** `undefined`: estado de publicação ainda desconhecido (não se presume nada). */
  published?: boolean; mayPublish: boolean; busy: boolean; sending: string; locked: boolean; waitSeconds: number;
  onConfirm: (g: Seen) => void; onRetry: () => void; onClose: () => void;
}) {
  const { kind, result, log, started, finished, saved } = job;
  const running = result.state === 'connecting';
  // Salvo depois de uma falha ("É este"): a janela passa a falar só do que ficou salvo.
  const failed = !running && !result.ok && !saved;
  const startFailed = result.state === 'error' && log.length === 0;
  const d = result.data as JobData;
  const total = formatElapsed(Math.round(((finished ?? started) - started) / 1000));
  const others = (d.seen ?? []).filter((g) => g.title_id !== d.title_id);
  const stages = STAGES.filter((s) => kind === 'detect' || s.id !== 'evidence');
  const reached = (id: string) => log.some((l) => STAGES.find((s) => s.id === id)!.match.test(l.text));
  const reachedIdx = Math.max(-1, ...stages.map((s, i) => (reached(s.id) ? i : -1)));
  // Falha: a etapa é a do passo em que o agente parou (data.step), não a última que apareceu no registro.
  const failedIdx = !running && !result.ok ? stages.findIndex((s) => s.match.test(String(d.step || ''))) : -1;
  const lastIdx = failedIdx >= 0 ? failedIdx : reachedIdx;
  const states = stages.map((s, i) => {
    if (!running && result.ok) return s.id === 'profile' && !reached('profile') ? 'Não necessário' : 'Concluído';
    if (i < lastIdx) return s.id === 'profile' && !reached('profile') ? 'Não necessário' : 'Concluído';
    if (i === lastIdx) return running ? 'Em execução' : 'Falhou';
    return running ? 'Na fila' : 'Não executado';
  });
  const done = states.filter((st) => ['Concluído', 'Não necessário'].includes(st)).length;
  const current = stages[states.indexOf('Em execução')]?.id ?? '';
  const steps = startFailed || (saved && !result.ok) ? [] : stages.map((s, i) => ({ id: s.id, label: s.label, kind: STAGE_KIND[states[i]] ?? 'skip', pill: states[i],
    detail: states[i] === 'Em execução' ? s.help : undefined }));
  const confirm = kind === 'detect' && !running && !saved && result.ok && Boolean(d.title_id);
  const heading = saved ? 'Jogo reconhecido' : running ? (log.length ? 'Em andamento' : 'Iniciando…')
    : startFailed ? 'Não foi possível iniciar' : !result.ok ? 'Não concluído'
    : kind === 'test' ? `Abertura confirmada em ${total}` : `Concluído em ${total}`;
  const message = saved ? 'As próximas preparações abrem e confirmam este jogo sozinhas.'
    : running ? (!log.length ? 'Preparando o pedido para o agente.' : kind === 'test' ? 'Abrindo o jogo no console.' : 'Procurando o jogo no console.')
    : startFailed ? 'Não foi possível iniciar. Tente de novo.' : !result.ok ? 'Não foi possível concluir. Confira o console.'
    : confirm ? 'Confira o print antes de salvar.' : d.title_id ? 'O console informou o código esperado.' : result.message;
  // Salvo pela equipe já vale como aprovado no servidor: o que pode faltar é publicar.
  const pending = !staff ? 'Falta enviar para a equipe aprovar, no quadro Publicação.'
    : published !== false ? '' : mayPublish ? 'Falta publicar o jogo no catálogo.' : 'Peça a um administrador para publicar o jogo.';
  const success = saved ? pending
    : !running && result.ok && kind === 'test' ? 'O jogo abre pelo menu do console.' : '';

  return <StepWindow title={kind === 'detect' ? 'Reconhecer jogo' : 'Testar abertura'} heading={heading} message={message}
    error={failed ? `Motivo: ${result.message}` : undefined}
    warning={running ? 'Não mexa no console nem no controle até terminar.' : undefined}
    progressLabel={kind === 'detect' ? 'Progresso do reconhecimento' : 'Progresso do teste'} done={done} total={stages.length} steps={steps}
    hideMeter={!running && !result.ok} running={running} startedAt={started}
    slowAfter={current === 'connect' ? SLOW_CONNECT_MS : SLOW_STAGE_MS} slowKey={current}
    slowMessage="Está demorando mais que o normal. O processo continua mesmo se você fechar esta janela."
    still={!running} onDismiss={running || busy ? undefined : onClose}
    before={<>
      <div className="spread"><strong>{title}</strong>{platform && <span className="pill">{platform}</span>}</div>
      {success && <div className="alert ok" role="status">{success}</div>}
      {d.screenshot && !running && !(saved && !result.ok) && <figure className="launch-evidence"><img src={`data:image/png;base64,${d.screenshot}`} alt="Tela do console com o jogo aberto" />
        <figcaption className="small muted">Print do console — vai junto com o jogo reconhecido para a equipe conferir.</figcaption></figure>}
      {!running && !startFailed && <div className="card stack small"><strong>Resumo</strong>
        <span>Tempo total: {total}</span>
        {d.path && <span>Caminho: {PATH_LABEL[d.path] ?? d.path}{d.tile ? ` (ícone ${d.tile} do menu)` : ''}</span>}
        {saved && saved.title_id !== d.title_id ? <span>Jogo salvo: <b>{saved.title_name || saved.title_id}</b> ({saved.title_id})</span>
          : d.title_id && <span>Jogo confirmado pelo console: <b>{d.title_name || d.title_id}</b> ({d.title_id})</span>}
        {(d.seen?.length ?? 0) > 0 && <span>Jogos abertos no caminho: {d.seen!.map((g) => `${g.title_name || g.title_id} (${g.title_id})`).join(', ')}</span>}
      </div>}
      {confirm && <div className="card"><b>É este o jogo “{title}”?</b></div>}
    </>}
    after={<>
      {kind === 'detect' && !running && !saved && others.length > 0 && <div className="card stack small">
        <span className="muted">Outros jogos abertos{result.ok ? '' : ' (nenhum com o nome cadastrado)'} — escolha se um deles é “{title}”:</span>
        {others.map((g) => <div className="spread" key={g.title_id}><span>{g.title_name || g.title_id} ({g.title_id})</span>
          <BusyButton busy={sending === `seen:${g.title_id}`} busyLabel="Salvando…" className="btn sm" disabled={busy} onClick={() => onConfirm(g)}>É este</BusyButton></div>)}
      </div>}
      {failed && waitSeconds > 0 && <p className="small muted" style={{ margin: 0 }}>Aguarde {waitSeconds} s para o próximo reconhecimento</p>}
      {log.length > 0 && <details className="small"><summary>Registro detalhado</summary>
        <ol className="launch-log">{log.map((l, i) => <li key={i}><span className="muted">{l.at}</span> {l.text}</li>)}</ol></details>}
    </>}
    actions={running
      // `detail > 1`: o segundo clique de um duplo em "Testar de novo" cairia neste botão e fecharia a janela.
      ? <button type="button" className="btn" data-autofocus onClick={(e) => { if (e.detail < 2) onClose(); }}>Fechar (continua no console)</button>
      : <>
        <button type="button" className={`btn ${!failed && !confirm ? 'primary' : ''}`} data-autofocus disabled={busy} onClick={onClose}>Fechar</button>
        {confirm && <BusyButton busy={sending === `seen:${d.title_id}`} busyLabel="Salvando…" className="btn primary" disabled={busy}
          onClick={() => onConfirm({ title_id: d.title_id!, title_name: d.title_name ?? '' })}>Sim, salvar</BusyButton>}
        {failed && <BusyButton busy={sending === kind} busyLabel={kind === 'detect' ? 'Reconhecendo…' : 'Testando…'} className="btn primary"
          disabled={busy || locked} onClick={onRetry}>{startFailed ? 'Tentar de novo' : kind === 'detect' ? 'Reconhecer de novo' : 'Testar de novo'}</BusyButton>}
      </>} />;
}

function ManualCodeHelp() {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="btn sm launch-help" aria-label="Como descobrir o código do jogo" onClick={() => setOpen(true)}>
      <CircleHelp size={15} aria-hidden /> Ajuda</button>
    {open && <ModalShell title="Como descobrir o código do jogo" onClose={() => setOpen(false)} allowEscape compact>
      <div className="stack">
        <p className="small muted" style={{ margin: 0 }}>O código tem 4 letras e 5 números: <b>CUSA</b> nos jogos de PS4 e <b>PPSA</b> nos de PS5 (ex.: CUSA05904).
          Prefira o botão “Reconhecer jogo”: ele lê o código direto do console e tira o print para a equipe.</p>
        <ol className="csg-steps">
          <li><span>1</span><div><b>Na PlayStation Store pelo navegador</b><p>Abra a página do jogo em store.playstation.com. O código aparece no endereço da página
            (ex.: …/UP9000-<b>CUSA05904</b>_00-…). Você também pode copiar e colar o link inteiro direto no campo do código.</p></div></li>
          <li><span>2</span><div><b>Na caixa do jogo físico</b><p>Procure na lateral ou na etiqueta do disco um código como <b>CUSA-05904</b>; digite sem o hífen.</p></div></li>
          <li><span>3</span><div><b>Confira a versão da sua região</b><p>Cada região tem um código. Use o da versão instalada no seu console (Brasil/América: geralmente começa com UP).</p></div></li>
        </ol>
      </div>
    </ModalShell>}
  </>;
}

const GAME_CODE_RE = /^[A-Z]{4}\d{5}(_\d{2})?$/;
const PRODUCT_CODE_IN_LINK_RE = /(?:^|[\/-])([A-Z]{4}\d{5})(?:_\d{2})?(?=[-_\/?#]|$)/;

function parseGameCodeInput(raw: string): { code: string; warning?: string } {
  const trimmed = raw.trim();
  const upper = trimmed.toUpperCase();
  if (trimmed.length <= 12) {
    return { code: upper.replace(/[^A-Z0-9_]/g, '').slice(0, 12) };
  }

  const isLinkOrProductId = /https?:/i.test(trimmed) || trimmed.includes('/') || trimmed.includes('.') || trimmed.includes('?')
    || /^[A-Z]{2}\d{4}-/.test(upper);

  if (isLinkOrProductId) {
    const match = upper.match(PRODUCT_CODE_IN_LINK_RE);
    if (match) return { code: match[1] };
    return {
      code: '',
      warning: 'Link sem código de produto (CUSA/PPSA). Abra a página /product/ do jogo.',
    };
  }

  return { code: upper.replace(/[^A-Z0-9_]/g, '').slice(0, 12) };
}

export function GameOpening({ base, game, agentReady, account, platform = '', jobLocked, waitSeconds = 0, onJobStart, onJobFinish, onSaved, onAdvanced }: {
  base: string; game: GameScript; agentReady: boolean; account: string | null; platform?: string;
  jobLocked: boolean; waitSeconds?: number; onJobStart: () => void; onJobFinish: () => void;
  onSaved: () => Promise<void>; onAdvanced?: () => void;
}) {
  const staff = base.startsWith('/admin');
  const { me } = useAuth();
  const detected = Boolean(game.title_id && game.detected_at);
  const mayPublish = staff && canStaffPublishGames(me);
  // Estado de publicação: o da listagem; se a API não o enviar (versão antiga em execução), lê o jogo no catálogo.
  // Enquanto o estado é desconhecido o botão fica desabilitado: nunca presumimos "não publicado".
  const showPublish = mayPublish && Boolean(game.title_id && game.detected_at && game.detection_approved_at);
  const [fetchedStatus, setFetchedStatus] = useState<string | undefined>(() => cachedGameStatus(game.game_id));
  const gameStatus = game.game_status ?? fetchedStatus;
  const gamePublished = gameStatus === 'published';
  const statusKnown = gameStatus !== undefined && gameStatus !== null;
  // Só jogos detectados e aprovados mostram o botão; só eles precisam do fallback (cache + dedupe: no máximo 1 GET por jogo/minuto).
  useEffect(() => {
    if (!showPublish || game.game_status != null) return;
    let alive = true;
    void loadGameStatus(game.game_id, (id) => get<{ status?: string }>(`/admin/games/${id}`)).then((st) => { if (alive && st) setFetchedStatus(st); });
    return () => { alive = false; };
  }, [showPublish, game.game_id, game.game_status]);
  const [job, setJob] = useState<Job>();
  const [code, setCode] = useState(game.title_id ?? '');
  const [codeWarning, setCodeWarning] = useState<string>();
  const [manual, setManual] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [notes, setNotes] = useState('');
  const [open, setOpen] = useState(false);
  const [sending, setSending] = useState('');   // só o botão da ação em andamento gira
  const act = (key: string, request: () => Promise<void>, ok?: string) => run(async () => {
    setSending(key);
    try { await request(); } finally { setSending(''); }
  }, ok);
  const review = (approve: boolean) => act(approve ? 'approve' : 'reject', async () => {
    await post(`${base}/launch-scripts/${game.game_id}/review`, { approve, notes });
    setRejecting(false); setNotes(''); await onSaved();
  }, approve ? 'Reconhecimento aprovado.' : 'Reconhecimento recusado: o proprietário vai refazer.');
  const { busy, msg, run } = useAction();
  const running = job?.result.state === 'connecting';
  const wasRunning = useRef(false);
  useEffect(() => {
    if (running && !wasRunning.current) {
      wasRunning.current = true;
      onJobStart();
    } else if (!running && wasRunning.current) {
      wasRunning.current = false;
      onJobFinish();
    }
  }, [running, onJobStart, onJobFinish]);
  useEffect(() => () => {
    if (wasRunning.current) {
      wasRunning.current = false;
      onJobFinish();
    }
  }, [onJobFinish]);
  const track = (r: AgentResult) => setJob((j) => {
    if (!j) return j;
    const text = (r.state === 'connecting' ? String((r.data as JobData).step || r.message).replace(/^"[^"]*":\s*/, '') : r.message).trim();
    const last = j.log[j.log.length - 1]?.text;
    const at = new Date().toLocaleTimeString('pt-BR', { timeZone: 'America/Fortaleza' });
    const finished = r.state === 'connecting' ? undefined : j.finished ?? Date.now();
    return { ...j, result: r, finished, log: text && text !== last ? [...j.log, { at, text }] : j.log };
  });
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => { get<AgentResult>(`${base}/launch-test`).then(track).catch(() => undefined); }, 2000);
    return () => window.clearInterval(timer);
  }, [running, base]);
  const start = (kind: 'detect' | 'test') => act(kind, async () => {
    setOpen(true);
    setJob({ kind, result: { ok: false, message: 'Iniciando…', state: 'connecting', data: {} }, started: Date.now(), log: [] });
    try {
      const r = await post<AgentResult>(`${base}/launch-scripts/${game.game_id}/${kind}`, { start: 'auto' });
      track(r);
    } catch (e) {
      setJob((j) => j ? { ...j, finished: Date.now(), result: { ok: false, message: (e as Error).message || 'Erro ao iniciar.', state: 'error', data: {} } } : j);
      throw e;
    }
  });
  const publishGame = () => act('publish', async () => {
    await patch(`/admin/games/${game.game_id}`, { status: 'published' });
    rememberGameStatus(game.game_id, 'published');
    setFetchedStatus('published');
    await onSaved();
  }, 'Jogo publicado no catálogo.');
  const saveTitle = (g: Seen, fromDetection: boolean) => act(fromDetection ? `seen:${g.title_id}` : 'code', async () => {
    await put(`${base}/launch-scripts/${game.game_id}/title`, { title_id: g.title_id, title_name: g.title_name, from_detection: fromDetection });
    // A janela com o resultado fica aberta até a pessoa fechar (decisão do dono).
    if (fromDetection && open) setJob((j) => j ? { ...j, saved: g } : j);
    else setJob(undefined);
    await onSaved();
    if (fromDetection && statusKnown && !gamePublished) toast('warn', unpublishedGameNotice([game.title], mayPublish) ?? '', unpublishedToastKey(base.split('/').at(-1)!));
  }, fromDetection ? 'Jogo reconhecido. As próximas preparações abrem e confirmam este jogo automaticamente.'
    : 'Código salvo. Reconheça o jogo no console para confirmar a detecção.');

  return <div className="card stack launch-opening">
    <div className="spread"><strong>{game.title}</strong>
      <div className="row" style={{ gap: 6 }}>
        {detected ? <StatusPill status="ok" map={{ ok: `Reconhecido · ${game.title_id}` }} tone="green" />
          : game.title_id ? <StatusPill status="pending" map={{ pending: `Código cadastrado · ${game.title_id} · falta detectar` }} />
          : game.steps.length ? <StatusPill status="s" map={{ s: `Roteiro · ${game.steps.length} passos` }} tone="amber" />
          : <StatusPill status="missing" map={{ missing: 'Não reconhecido' }} tone="red" />}
        {detected && (game.detection_approved_at ? <StatusPill status="a" map={{ a: 'Aprovado pela equipe' }} tone="green" />
          : game.detection_submitted_at ? <StatusPill status="w" map={{ w: 'Aguardando a equipe' }} tone="amber" />
          : <StatusPill status="n" map={{ n: 'Não enviado à equipe' }} tone="purple" />)}
        {staff && gamePublished && <StatusPill status="p" map={{ p: 'Jogo publicado' }} tone="green" />}
      </div></div>
    {msg}
    {!staff && detected && !game.detection_approved_at && !game.detection_submitted_at && <p className="small muted" style={{ margin: 0 }}>
      <b>Não enviado à equipe:</b> use o botão de envio no quadro Publicação, abaixo. Com o console publicado, ele sai do ar até a aprovação.</p>}
    {game.detection_notes && !game.detection_approved_at && <div className="owner-review-notes">
      <span className="owner-review-notes-label">Equipe recusou o reconhecimento</span><p>{game.detection_notes}</p></div>}
    {staff && detected && !game.detection_approved_at && <div className="launch-review stack">
      <b className="small">{game.detection_submitted_at ? 'O proprietário enviou este reconhecimento. Confira o print e aprove.' : 'Reconhecimento ainda não enviado pelo proprietário.'}</b>
      {rejecting && <Field label="O que o proprietário precisa corrigir"><textarea maxLength={500} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>}
      <div className="row">
        {!rejecting && <BusyButton key="approve" busy={sending === 'approve'} busyLabel="Aprovando…" className="btn primary sm" disabled={busy} onClick={() => void review(true)}>Aprovar reconhecimento</BusyButton>}
        {rejecting ? <><BusyButton key="reject" busy={sending === 'reject'} busyLabel="Recusando…" className="btn danger sm" disabled={busy || notes.trim().length < 3} onClick={() => void review(false)}>Confirmar recusa</BusyButton>
          <button className="btn sm" onClick={() => setRejecting(false)}>Cancelar</button></>
          : <button className="btn danger sm" disabled={busy} onClick={() => setRejecting(true)}>Recusar</button>}
      </div>
    </div>}
    {!staff && !game.title_id ? <>
      <ol className="launch-howto">
        <li><span aria-hidden><Gamepad2 size={20} /></span><div><b>1. Abra este jogo uma vez no console</b><small>ele passa a ser o primeiro do menu</small></div></li>
        <li><span aria-hidden><UserRound size={20} /></span><div><b>2. Deixe o perfil {account || 'da conta PSN vinculada'} como Online</b><small>Perfil &gt; Definir status online</small></div></li>
      </ol>
      <p className="small muted" style={{ margin: 0 }}>O sistema abre os últimos jogos do menu, um por um, até achar o jogo e tira print para conferência.</p>
    </> : game.title_id ? <p className="small muted" style={{ margin: 0 }}>O sistema abre <b>{game.title_name || game.title_id}</b> pelo menu do console
      e só libera o jogador depois que o próprio console confirmar o código {game.title_id}.
      {game.detected_at && <> Reconhecido em {new Date(game.detected_at).toLocaleString('pt-BR', { timeZone: 'America/Fortaleza' })}.</>}</p>
      : <p className="small muted" style={{ margin: 0 }}>Antes de reconhecer: <b>abra este jogo uma vez no console</b> (ele passa a ser o primeiro do menu)
        e deixe o perfil com o status <b>Online</b> (Perfil &gt; Definir status online). O perfil em uso no console precisa ser a conta PSN
        vinculada{account ? <> (<b>{account}</b>)</> : ''}. O sistema abre os últimos jogos do menu, um por vez,
        até achar o que tem o nome deste jogo, e tira um print para a equipe conferir.</p>}
    {game.evidence_png && <details className="small"><summary>Print do reconhecimento</summary>
      <img className="launch-evidence-thumb" src={`data:image/png;base64,${game.evidence_png}`} alt={`Print do reconhecimento de ${game.title}`} /></details>}
    {job && !running && !job.result.ok && !job.saved && <div className="alert error" role="alert"><div>{job.result.message}</div></div>}
    {staff ? <>
      <div className="row">
        <BusyButton key="detect" busy={sending === 'detect'} busyLabel="Reconhecendo…" className="btn primary sm" disabled={busy || running || !agentReady || jobLocked} onClick={() => void start('detect')}>
          {running && job?.kind === 'detect' ? 'Reconhecendo…' : detected ? 'Reconhecer de novo' : 'Reconhecer jogo'}</BusyButton>
        {(game.title_id || game.steps.length > 0) && <BusyButton key="test" busy={sending === 'test'} busyLabel="Testando…" className="btn sm" disabled={busy || running || !agentReady || jobLocked} onClick={() => void start('test')}>
          {running && job?.kind === 'test' ? 'Testando…' : 'Testar abertura'}</BusyButton>}
        {job && <button className="btn sm" onClick={() => setOpen(true)}>{running ? 'Ver andamento' : 'Ver resumo'}</button>}
        {onAdvanced && <button className="btn sm" onClick={onAdvanced}>Roteiro avançado</button>}
        {showPublish && <BusyButton key="publish" busy={sending === 'publish'} busyLabel="Publicando…" className="btn sm" disabled={busy || running || !statusKnown || !canPublishDetectedGame({ ...game, game_status: gameStatus })} onClick={() => void publishGame()}
          title={gamePublished ? 'Este jogo já está publicado no catálogo' : !statusKnown ? 'Verificando se o jogo já está publicado…'
            : 'Publica este jogo no catálogo (mesma ação de Catálogo > Jogos)'}>
          Publicar</BusyButton>}
      </div>
      {staff && !gamePublished && detected && !game.detection_approved_at && <p className="small muted" style={{ margin: 0 }}>
        Aprove o reconhecimento para poder publicar este jogo.</p>}
      <div className="launch-manual">
        <div className="row" style={{ gap: 8 }}>
          <label className={`${switchStyles.switchRow} owner-switch-row`}>
            <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={manual} onChange={(e) => setManual(e.target.checked)} />
            Informar o código do jogo manualmente</label>
          <ManualCodeHelp />
        </div>
        {manual && <div className="row launch-manual-fields">
          <Field label="Código do jogo (CUSA/PPSA)" help="Código do jogo ou link da PS Store." error={codeWarning}><input value={code} maxLength={300} placeholder="CUSA05904 ou link da PS Store"
            onChange={(e) => {
              const parsed = parseGameCodeInput(e.target.value);
              setCode(parsed.code);
              setCodeWarning(parsed.warning);
            }} /></Field>
          <BusyButton busy={sending === 'code'} busyLabel="Salvando…" className="btn" disabled={busy || !GAME_CODE_RE.test(code)}
            onClick={() => void saveTitle({ title_id: code, title_name: game.title_name ?? '' }, false)}>Salvar código</BusyButton>
        </div>}
      </div>
    </> : <div className="launch-bar">
      <div className="row">
        <BusyButton key="detect" busy={sending === 'detect'} busyLabel="Reconhecendo…" className="btn primary sm" disabled={busy || running || !agentReady || jobLocked} onClick={() => void start('detect')}>
          {running && job?.kind === 'detect' ? 'Reconhecendo…' : detected ? 'Reconhecer de novo' : 'Reconhecer jogo'}</BusyButton>
        {(game.title_id || game.steps.length > 0) && <BusyButton key="test" busy={sending === 'test'} busyLabel="Testando…" className="btn sm" disabled={busy || running || !agentReady || jobLocked} onClick={() => void start('test')}>
          {running && job?.kind === 'test' ? 'Testando…' : 'Testar abertura'}</BusyButton>}
        {job && <button className="btn sm" onClick={() => setOpen(true)}>{running ? 'Ver andamento' : 'Ver resumo'}</button>}
        {onAdvanced && <button className="btn sm" onClick={onAdvanced}>Roteiro avançado</button>}
        {showPublish && <BusyButton key="publish" busy={sending === 'publish'} busyLabel="Publicando…" className="btn sm" disabled={busy || running || !statusKnown || !canPublishDetectedGame({ ...game, game_status: gameStatus })} onClick={() => void publishGame()}
          title={gamePublished ? 'Este jogo já está publicado no catálogo' : !statusKnown ? 'Verificando se o jogo já está publicado…'
            : 'Publica este jogo no catálogo (mesma ação de Catálogo > Jogos)'}>
          Publicar</BusyButton>}
      </div>
      <div className="launch-manual">
        <div className="row" style={{ gap: 8 }}>
          <label className={`${switchStyles.switchRow} owner-switch-row`}>
            <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={manual} onChange={(e) => setManual(e.target.checked)} />
            Informar o código do jogo manualmente</label>
          <ManualCodeHelp />
        </div>
        {manual && <div className="row launch-manual-fields">
          <Field label="Código do jogo (CUSA/PPSA)" help="Código do jogo ou link da PS Store." error={codeWarning}><input value={code} maxLength={300} placeholder="CUSA05904 ou link da PS Store"
            onChange={(e) => {
              const parsed = parseGameCodeInput(e.target.value);
              setCode(parsed.code);
              setCodeWarning(parsed.warning);
            }} /></Field>
          <BusyButton busy={sending === 'code'} busyLabel="Salvando…" className="btn" disabled={busy || !GAME_CODE_RE.test(code)}
            onClick={() => void saveTitle({ title_id: code, title_name: game.title_name ?? '' }, false)}>Salvar código</BusyButton>
        </div>}
      </div>
    </div>}
    {job && open && (() => {
      const progress = <OpeningProgress job={job} title={game.title} platform={platform} staff={staff}
        published={statusKnown ? gamePublished : undefined} mayPublish={mayPublish} busy={busy} sending={sending}
        locked={jobLocked || !agentReady} waitSeconds={waitSeconds}
        onConfirm={(g) => void saveTitle(g, true)} onRetry={() => void start(job.kind)}
        onClose={() => { setOpen(false); if (job.saved) setJob(undefined); }} />;
      return typeof document !== 'undefined' ? createPortal(progress, document.body) : progress;
    })()}
  </div>;
}

/** Abertura dos jogos de um console (proprietário: base /owner/consoles/ID; equipe: /admin/consoles/ID). */
export default function LaunchScripts({ base, onChange }: { base: string; onChange?: () => void }) {
  const data = useApi<ScriptList>(`${base}/launch-scripts`);
  const [editing, setEditing] = useState<string>();
  const [anyRunning, setAnyRunning] = useState(false);
  const [batch, setBatch] = useState<RecognitionProgress[]>([]);
  const batchRunning = useRef(false);
  const batchLifetime = useRef({ stopped: false });
  useEffect(() => {
    const lifetime = { stopped: false };
    batchLifetime.current = lifetime;
    setBatch([]);
    return () => { lifetime.stopped = true; };
  }, [base]);
  const [cooldownUntil, setCooldownUntil] = useState<number | null>(null);
  const [cooldownSeconds, setCooldownSeconds] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const [listMaxHeight, setListMaxHeight] = useState<number>();
  const d = data.data;
  const game = d?.games.find((g) => g.game_id === editing);
  const staff = base.startsWith('/admin');
  const guideSignature = d ? detectGuideSignature(d.games) : null;
  const [understood, acknowledge] = useDetectGuideAck(base, guideSignature);
  useEffect(() => {
    setAnyRunning(false);
    setCooldownUntil(null);
    setCooldownSeconds(0);
  }, [base]);
  useEffect(() => {
    if (cooldownUntil === null) {
      setCooldownSeconds(0);
      return;
    }
    const update = () => {
      const remaining = Math.ceil((cooldownUntil - Date.now()) / 1000);
      if (remaining <= 0) {
        setCooldownUntil(null);
        setCooldownSeconds(0);
      } else {
        setCooldownSeconds(remaining);
      }
    };
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [cooldownUntil]);
  const handleJobStart = useCallback(() => {
    setAnyRunning(true);
  }, []);
  const handleJobFinish = useCallback(() => {
    setAnyRunning(false);
    setCooldownUntil(Date.now() + 30_000);
    setCooldownSeconds(30);
  }, []);
  const reloadData = data.reload;
  const handleSaved = useCallback(async () => {
    notifyDetectionChanged(base.split('/').at(-1)!);
    await reloadData();
    // Card 586: ao salvar/alterar jogo detectado, a liberação do Detectar jogo reinicia (exige novo "Entendi").
    if (!staff) acknowledge(false);
    onChange?.();
  }, [base, staff, acknowledge, reloadData, onChange]);
  const gameCount = d?.games.length ?? 0;
  useEffect(() => {
    const el = listRef.current;
    if (!el || gameCount <= 2 || editing) {
      setListMaxHeight(undefined);
      return;
    }
    const measure = () => {
      const first = el.children[0] as HTMLElement | undefined;
      const second = el.children[1] as HTMLElement | undefined;
      if (!first || !second) return;
      const h = Math.ceil(second.getBoundingClientRect().bottom - first.getBoundingClientRect().top);
      if (h > 0) setListMaxHeight(h);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    if (el.children[0]) ro.observe(el.children[0]);
    if (el.children[1]) ro.observe(el.children[1]);
    return () => ro.disconnect();
  }, [gameCount, editing, d]);
  if (data.loading && !d) return <Loading />;
  if (data.error) return <ErrorBox error={data.error} onRetry={data.reload} />;
  if (!d) return null;
  const scrollable = d.games.length > 2;
  const jobLocked = anyRunning || cooldownSeconds > 0;
  async function recognizeAll(failedOnly = false) {
    if (batchRunning.current || jobLocked || !d) return;
    batchRunning.current = true;
    const lifetime = batchLifetime.current;
    const prior = failedOnly ? batch.filter(row => row.state === 'saved') : [];
    const failed = new Set(batch.filter(row => row.state === 'failed').map(row => row.game_id));
    const games = d.games.filter(row => !failedOnly || failed.has(row.game_id));
    handleJobStart();
    try {
      await recognizeGames(games, {
        token: () => crypto.randomUUID(),
        start: (g, token) => post<AgentResult>(`${base}/launch-scripts/${g.game_id}/detect`, { recognition_token: token }),
        poll: () => get<AgentResult>(`${base}/launch-test`),
        save: async (g, token, result) => {
          await put(`${base}/launch-scripts/${g.game_id}/title`, {
            recognition_token: token, from_detection: true,
            title_id: result.data.title_id, title_name: result.data.title_name,
          });
        },
        progress: rows => { if (!lifetime.stopped) setBatch([...prior, ...rows]); },
        wait: () => new Promise(resolve => window.setTimeout(resolve, 2000)),
        stopped: () => lifetime.stopped,
      });
      if (!lifetime.stopped) await handleSaved();
    } finally {
      batchRunning.current = false;
      if (!lifetime.stopped) handleJobFinish();
    }
  }
  return <div className={staff ? 'stack' : 'stack owner-detect'}>
    {!d.agent_ready && <Alert kind="info">Reconhecer e testar ficam disponíveis depois que o console for aprovado e a conexão for aplicada a um agente.</Alert>}
    {game ? <Editor key={game.game_id} base={base} game={game} buttons={d.buttons} onSaved={handleSaved} onClose={() => setEditing(undefined)} />
      : d.games.length === 0 ? <p className="muted">Nenhum jogo vinculado a este console. Vincule os jogos no cadastro do console.</p>
      : <>
        {!staff && <div className={`row launch-guide${understood ? ' done' : ''}`}>
          {understood && <CheckCircle2 size={20} aria-hidden />}
          <span className="small">{understood ? 'Confirmado: você sabe como deixar o console. Pode reconhecer os jogos.'
            : <>Antes de reconhecer, clique em <b>Como deixar o console</b>, leia o passo a passo e confirme que entendeu.</>}</span>
          <ConsoleStateGuide acknowledged={understood} onAcknowledge={acknowledge} platformCode={d.console.platform_code} /></div>}
        {cooldownSeconds > 0 && <p className="launch-cooldown small" role="status" aria-live="polite">
          Aguarde {cooldownSeconds} s para o próximo reconhecimento</p>}
        <fieldset className="launch-games" disabled={!staff && !understood} aria-describedby={!staff && !understood ? 'launch-locked-note' : undefined}>
          <div className="stack" style={{ gap: 8 }}>
            {(staff || !RECOGNIZE_ALL_PAUSED) && <p className="small muted launch-intro">O “Reconhecer todos”{RECOGNIZE_ALL_PAUSED && ', desativado por enquanto,'} abre, confirma e fecha os jogos vinculados um por um. Como isso
              mexe no console, ele precisa estar em manutenção e sem sessão, preparo ou reserva ativa, para não atrapalhar quem
              vai jogar. As capturas ficam no agente.</p>}
            <div className="row">
              <button className={!staff && RECOGNIZE_ALL_PAUSED ? 'btn sm' : 'btn primary sm'} disabled={RECOGNIZE_ALL_PAUSED || jobLocked || !d.agent_ready}
                title={RECOGNIZE_ALL_PAUSED ? 'Desativado temporariamente (MEL-0058 em ajuste).' : undefined}
                onClick={() => void recognizeAll()}>{!staff && RECOGNIZE_ALL_PAUSED && <Lock size={14} aria-hidden />} Reconhecer todos</button>
              {RECOGNIZE_ALL_PAUSED && <span className="small muted">Desativado temporariamente.</span>}
              {batch.some(row => row.state === 'failed') && <button className="btn sm" disabled={RECOGNIZE_ALL_PAUSED || jobLocked || !d.agent_ready}
                onClick={() => void recognizeAll(true)}>Repetir somente os que falharam</button>}
            </div>
            {batch.length > 0 && <ul className="small" aria-live="polite">{batch.map(row => <li key={row.game_id}>
              <b>{row.title}</b>: {row.message}</li>)}</ul>}
          </div>
          {!staff && !understood && <p id="launch-locked-note" className="launch-locked-note small">Reconhecimento bloqueado até você confirmar como o console deve ficar.</p>}
          <div
            ref={listRef}
            className="launch-games-list"
            data-scrollable={scrollable ? 'true' : undefined}
            style={scrollable && listMaxHeight ? { maxHeight: listMaxHeight } : undefined}
            tabIndex={scrollable ? 0 : undefined}
            role={scrollable ? 'region' : undefined}
            aria-label={scrollable ? 'Jogos vinculados ao console' : undefined}
          >
            {d.games.map((g) => <GameOpening key={g.game_id} base={base} game={g} agentReady={d.agent_ready} account={d.psn_online_id}
              platform={d.console.platform_code} waitSeconds={cooldownSeconds} jobLocked={jobLocked} onJobStart={handleJobStart} onJobFinish={handleJobFinish}
              onSaved={handleSaved} onAdvanced={staff ? () => setEditing(g.game_id) : undefined} />)}
          </div>
        </fieldset>
      </>}
  </div>;
}

'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { usePathname } from 'next/navigation';
import { Send, X } from 'lucide-react';
import { ApiError, get, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import styles from './AiAssistant.module.css';

type Msg = { role: 'user' | 'assistant'; content: string };
type Pos = { x: number; y: number };
const POS_KEY = 'tg-ai-fab-pos';
const SIZE = 64;

function clamp(p: Pos): Pos {
  const w = typeof window === 'undefined' ? 1000 : window.innerWidth;
  const h = typeof window === 'undefined' ? 800 : window.innerHeight;
  return { x: Math.min(Math.max(8, p.x), w - SIZE - 8), y: Math.min(Math.max(8, p.y), h - SIZE - 8) };
}

/** Botão flutuante arrastável do assistente de IA (MEL-0086). Texto sempre como texto puro. */
export default function AiAssistant() {
  const { me } = useAuth();
  const path = usePathname();
  const [enabled, setEnabled] = useState(false);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<Pos | null>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const conv = useRef<string | null>(null);
  const drag = useRef<{ dx: number; dy: number; moved: boolean } | null>(null);
  const log = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!me) { setEnabled(false); return; }
    let alive = true;
    get<{ enabled: boolean }>('/ai/status').then((s) => { if (alive) setEnabled(Boolean(s.enabled)); }).catch(() => { if (alive) setEnabled(false); });
    return () => { alive = false; };
  }, [me]);

  useEffect(() => {
    let saved: Pos | null = null;
    try { saved = JSON.parse(localStorage.getItem(POS_KEY) || 'null'); } catch { /* sem posição salva */ }
    setPos(clamp(saved && typeof saved.x === 'number' ? saved : { x: window.innerWidth - SIZE - 16, y: window.innerHeight - SIZE - 88 }));
    const onResize = () => setPos((p) => (p ? clamp(p) : p));
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  useEffect(() => { log.current?.scrollTo({ top: log.current.scrollHeight }); }, [msgs, busy]);

  const onDown = (e: React.PointerEvent) => {
    if (!pos) return;
    drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y, moved: false };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };
  const onMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const next = clamp({ x: e.clientX - d.dx, y: e.clientY - d.dy });
    if (!d.moved && pos && Math.hypot(next.x - pos.x, next.y - pos.y) < 4) return;
    d.moved = true;
    setPos(next);
  };
  const onUp = () => {
    const d = drag.current;
    drag.current = null;
    if (!d) return;
    if (d.moved) { try { localStorage.setItem(POS_KEY, JSON.stringify(pos)); } catch { /* sem armazenamento */ } }
    else setOpen((v) => !v);
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (!pos) return;
    const step = 24;
    const move: Record<string, Pos> = { ArrowLeft: { x: -step, y: 0 }, ArrowRight: { x: step, y: 0 }, ArrowUp: { x: 0, y: -step }, ArrowDown: { x: 0, y: step } };
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpen((v) => !v); return; }
    const m = move[e.key];
    if (m && e.shiftKey) {
      e.preventDefault();
      const next = clamp({ x: pos.x + m.x, y: pos.y + m.y });
      setPos(next);
      try { localStorage.setItem(POS_KEY, JSON.stringify(next)); } catch { /* sem armazenamento */ }
    }
  };

  const send = useCallback(async () => {
    const value = text.trim();
    if (!value || busy) return;
    setBusy(true); setError(''); setText('');
    setMsgs((m) => [...m, { role: 'user', content: value }]);
    try {
      const r = await post<{ conversation_id: string; answer: string }>('/ai/chat', { message: value, conversation_id: conv.current });
      conv.current = r.conversation_id;
      setMsgs((m) => [...m, { role: 'assistant', content: r.answer }]);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível responder agora. Tente de novo.');
    }
    setBusy(false);
  }, [text, busy]);

  if (!me || !enabled || !pos || path === '/suporte' || path.startsWith('/suporte/')) return null;
  const panelLeft = Math.min(Math.max(8, pos.x + SIZE - 380), Math.max(8, window.innerWidth - 388));
  const panelTop = pos.y > window.innerHeight / 2 ? Math.max(8, pos.y - 528) : pos.y + SIZE + 8;
  return <>
    <button type="button" className={styles.fab} style={{ left: pos.x, top: pos.y }} aria-label={open ? 'Fechar assistente' : 'Abrir assistente de dúvidas'}
      aria-expanded={open} onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => { drag.current = null; }} onKeyDown={onKey}>
      {open ? <X size={22} aria-hidden /> : <img src="/assets/ai-bot.gif" alt="" width={64} height={61} draggable={false} className={styles.bot_icon} />}
    </button>
    {open && <section className={styles.panel} style={{ left: panelLeft, top: panelTop }} role="dialog" aria-label="Assistente de dúvidas">
      <div className={styles.head}><b className={styles.title}><img src="/assets/ai-bot.gif" alt="" width={28} height={27} draggable={false} />Assistente</b><button type="button" className="icon-btn" aria-label="Fechar" onClick={() => setOpen(false)}><X size={16} /></button></div>
      <div className={styles.log} ref={log} aria-live="polite">
        {msgs.length === 0 && <p className={styles.hint}>Tire dúvidas sobre reservas, pagamentos e como jogar. Eu só informo: para estorno, cancelamento ou alterações, abra um chamado de suporte. Dica: arraste o botão para onde preferir.</p>}
        {msgs.map((m, i) => <div key={i} className={`${styles.msg} ${m.role === 'user' ? styles.user : styles.bot}`}>{m.content}</div>)}
        {busy && <p className={styles.hint}>Pensando…</p>}
        {error && <p className={styles.hint} role="alert">{error}</p>}
      </div>
      <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <input value={text} maxLength={1000} onChange={(e) => setText(e.target.value)} placeholder="Escreva sua dúvida" aria-label="Sua dúvida" />
        <button className="btn primary" disabled={busy || !text.trim()} aria-label="Enviar"><Send size={16} aria-hidden /></button>
      </form>
    </section>}
  </>;
}

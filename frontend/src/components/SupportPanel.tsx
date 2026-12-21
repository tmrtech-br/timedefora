'use client';
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react';
import { Activity, Headphones, Paperclip, RefreshCw, Send, X } from 'lucide-react';
import { ApiError, api, get, post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { TICKET_STATUS, time } from '@/lib/format';
import { buildSessionDiagnostic, type SessionDiagnosticInput } from '@/lib/session-diagnostics';
import { videoDiagnosticToReportPayload } from '@/lib/video-diagnostics';
import { Alert } from './ui';
import styles from './SupportPanel.module.css';
import SessionMetrics from './SessionMetrics';
import type { VideoStats } from './ConsoleVideo';

type Msg = { id: string; body: string; is_staff: boolean; author: string; created_at: string };
type Attachment = { id: string; mime_type: string; size_bytes: number; created_at: string };
type Ticket = { id: string; subject: string; status: string; reservation_id: string | null; messages?: Msg[]; attachments?: Attachment[] };

const QUICK = ['A imagem está travando ou com atraso', 'O controle não responde', 'Estou sem áudio', 'O jogo errado está aberto', 'Outro problema'];
const MAX_FILES = 3;
const MAX_BYTES = 1024 * 1024;
const ALLOWED_MIME = new Set(['image/png', 'image/jpeg', 'image/webp']);

/**
 * Suporte durante a partida, num painel lateral: o jogo continua visível (e o tempo correndo) enquanto o jogador
 * fala com a equipe. Reaproveita o chamado aberto desta reserva; sem chamado, faz diagnóstico real e abre chamado
 * marcado como "Sessão" com contexto técnico obrigatório e até 3 imagens.
 */
export default function SupportPanel({ open, onClose, reservationId, game, consoleName, onStaffReply, sessionDiagnostic, streamMetrics }: {
  open: boolean;
  onClose: () => void;
  reservationId?: string;
  game?: string;
  consoleName?: string;
  onStaffReply?: (count: number) => void;
  sessionDiagnostic?: SessionDiagnosticInput;
  streamMetrics?: Partial<VideoStats>;
}) {
  const subject = reservationId ? `Sessão: ${game} em ${consoleName}`.slice(0, 140) : 'Portal do proprietário';
  const features = useFeatures();
  const attachmentsEnabled = features?.support_attachments_enabled !== false;
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [showForm, setShowForm] = useState(!reservationId);
  const [netPingMs, setNetPingMs] = useState<number | null>(null);
  const [pinging, setPinging] = useState(false);
  const [copiedDiag, setCopiedDiag] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const list = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const seen = useRef(0);

  const runPing = useCallback(async () => {
    if (!reservationId) return;
    setPinging(true);
    try {
      const t0 = performance.now();
      const res = await fetch(`/api/net/ping?t=${Date.now()}`, { cache: 'no-store' });
      if (res.ok || res.status === 204) {
        setNetPingMs(Math.max(1, Math.round(performance.now() - t0)));
      }
    } catch {
      /* mantém valor anterior ou não disponível */
    } finally {
      setPinging(false);
    }
  }, [reservationId]);

  const load = useCallback(async () => {
    try {
      const all = await get<Ticket[]>('/support/tickets');
      const mine = all.find((t) => t.status !== 'closed' && (reservationId
        ? t.reservation_id === reservationId : !t.reservation_id && t.subject === subject));
      setTicket(mine ? await get<Ticket>(`/support/tickets/${mine.id}`) : null);
    } catch { /* mantém o que já está na tela */ }
    setLoaded(true);
  }, [reservationId, subject]);

  useEffect(() => {
    if (!open && !reservationId) return;
    load();
    const t = setInterval(load, open ? 5000 : 20000);
    return () => clearInterval(t);
  }, [load, open, reservationId]);

  useEffect(() => {
    if (open && reservationId) void runPing();
  }, [open, reservationId, runPing]);

  const staff = (ticket?.messages || []).filter((m) => m.is_staff).length;
  useEffect(() => {
    if (open) { seen.current = staff; onStaffReply?.(0); }
    else if (staff > seen.current) onStaffReply?.(staff - seen.current);
  }, [staff, open, onStaffReply]);
  useEffect(() => { if (open && list.current && ticket?.messages?.length) list.current.scrollTop = list.current.scrollHeight; }, [open, ticket?.messages?.length]);

  const diag = useMemo(() => {
    if (!reservationId) return null;
    const base: SessionDiagnosticInput = sessionDiagnostic ?? {
      sessionId: '',
      reservationId,
      game: game || '',
      consoleName: consoleName || '',
      inputDevice: 'gamepad',
      simulated: false,
      vstats: null,
      muted: false,
      hasToken: true,
      inputStatus: 'não disponível',
      hasAudioTrack: null,
      audioTrackEnabled: null,
    };
    return buildSessionDiagnostic(base, netPingMs);
  }, [reservationId, sessionDiagnostic, game, consoleName, netPingMs]);

  const existingCount = ticket?.attachments?.length ?? 0;
  const remainingSlots = Math.max(0, MAX_FILES - existingCount);

  function onPickFiles(e: ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(e.target.files || []);
    e.target.value = '';
    if (!picked.length) return;
    setErr('');
    const next = [...files];
    for (const f of picked) {
      if (next.length >= remainingSlots) {
        setErr(`Você pode enviar no máximo ${MAX_FILES} imagens por chamado.`);
        break;
      }
      if (!ALLOWED_MIME.has(f.type)) {
        setErr('Envie apenas imagens PNG, JPEG ou WebP.');
        continue;
      }
      if (f.size > MAX_BYTES) {
        setErr(`A imagem "${f.name}" passa de 1 MB.`);
        continue;
      }
      next.push(f);
    }
    setFiles(next);
  }

  async function uploadFiles(ticketId: string, toUpload: File[]) {
    for (const f of toUpload) {
      const fd = new FormData();
      fd.append('file', f);
      await api(`/support/tickets/${ticketId}/attachments`, { method: 'POST', body: fd });
    }
  }

  async function send() {
    const body = text.trim();
    if (body.length < 3 && !(ticket && files.length > 0)) {
      setErr('Descreva o problema (mínimo 3 caracteres).');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      let targetTicketId = ticket?.id;
      if (ticket) {
        if (body.length >= 1) {
          await post(`/support/tickets/${ticket.id}/messages`, { body });
        }
      } else {
        const created = await post<{ id: string }>('/support/tickets', {
          subject,
          category: reservationId ? 'sessao' : 'geral',
          message: body,
          reservation_id: reservationId,
          ...(reservationId && diag ? { technical_context: diag.technicalContext } : {}),
        });
        targetTicketId = created.id;
      }
      if (targetTicketId && files.length > 0) {
        await uploadFiles(targetTicketId, files);
      }
      setText('');
      setFiles([]);
      await load();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Não foi possível enviar. Tente de novo.');
    }
    setBusy(false);
  }

  if (!open) return null;
  const formVisible = Boolean(ticket) || !reservationId || showForm;
  // O diagnóstico existente já exibe algumas medições; acrescente apenas as ausentes.
  const shown: (keyof VideoStats)[] = [];
  if (loaded && !ticket && diag && streamMetrics) {
    const network = diag.axes.find(a => a.key === 'rede')?.detail || '';
    const video = diag.axes.find(a => a.key === 'video')?.detail || '';
    if (streamMetrics.fps != null && video.includes(`${streamMetrics.fps} FPS`)) shown.push('fps');
    if (streamMetrics.bitrate_kbps != null && video.includes(`${streamMetrics.bitrate_kbps} kbps`)) shown.push('bitrate_kbps');
    if (streamMetrics.rtt_ms != null && network.includes(`latência ${streamMetrics.rtt_ms} ms`)) shown.push('rtt_ms');
    if (streamMetrics.jitter_ms != null && network.includes(`variação ${streamMetrics.jitter_ms} ms`)) shown.push('jitter_ms');
    if (streamMetrics.packet_loss_pct != null && network.includes(`perda ${streamMetrics.packet_loss_pct}%`)) shown.push('packet_loss_pct');
  }

  return (
    <aside className={`support-panel${reservationId ? '' : ' owner-support-panel'}`} role="dialog" aria-label={reservationId ? 'Suporte durante a partida' : 'Suporte do proprietário'}>
      <header>
        <div><b><Headphones size={16} aria-hidden /> Suporte</b>
          <small>{ticket ? `${TICKET_STATUS[ticket.status] || ticket.status} · resposta aqui mesmo` : reservationId ? 'Seu jogo continua rodando enquanto fala com a gente' : subject}</small></div>
        <button className="icon-btn" onClick={onClose} aria-label="Fechar suporte"><X size={18} /></button>
      </header>
      <div className="support-body" ref={list}>
        {streamMetrics && <SessionMetrics metrics={streamMetrics} shown={shown} />}
        {!loaded ? <p className="small muted">Carregando…</p> : ticket ? (
          <>
            {(ticket.messages || []).map((m) => (
              <div key={m.id} className={`support-msg ${m.is_staff ? 'staff' : 'me'}`}>
                <span className="who">{m.is_staff ? 'Equipe timedefora' : 'Você'} · {time(m.created_at)}</span>
                <p>{m.body}</p>
              </div>
            ))}
            {ticket.attachments && ticket.attachments.length > 0 && (
              <div className={styles.attachGrid} aria-label="Anexos do chamado">
                {ticket.attachments.map((att, idx) => (
                  <a key={att.id} className={styles.attachThumb} href={`/api/support/attachments/${att.id}`} target="_blank" rel="noopener noreferrer">
                    <img src={`/api/support/attachments/${att.id}`} alt={`Anexo ${idx + 1}`} />
                    <span>Anexo {idx + 1} · {Math.max(1, Math.round(att.size_bytes / 1024))} KB</span>
                  </a>
                ))}
              </div>
            )}
          </>
        ) : (
          <div className="stack" style={{ gap: 10 }}>
            {diag && (
              <section className={styles.diagCard} aria-label="Diagnóstico da sessão">
                <div className={styles.diagHead}>
                  <strong><Activity size={14} aria-hidden /> Diagnóstico em tempo real</strong>
                  <button type="button" className="btn sm" onClick={() => void runPing()} disabled={pinging}>
                    <RefreshCw size={12} aria-hidden /> {pinging ? 'Medindo…' : 'Atualizar'}
                  </button>
                </div>
                <ul className={styles.diagAxes}>
                  {diag.axes.map((ax) => (
                    <li key={ax.key} className={styles.diagAxis} data-status={ax.status}>
                      <strong>{ax.label}</strong>
                      <span>{ax.detail}</span>
                    </li>
                  ))}
                </ul>
                {diag.videoDiagnosticItems && (
                  <div className={styles.diagVideo} aria-label="Diagnóstico local de vídeo">
                    <div className={styles.diagHead}>
                      <strong className={styles.diagVideoTitle}>Vídeo (local)</strong>
                      {sessionDiagnostic?.videoDiagnostic && (
                        <button
                          type="button"
                          className="btn sm"
                          onClick={() => {
                            const payload = {
                              session_id: sessionDiagnostic.sessionId,
                              captured_at: new Date().toISOString(),
                              metrics: videoDiagnosticToReportPayload(sessionDiagnostic.videoDiagnostic!),
                            };
                            void navigator.clipboard?.writeText(JSON.stringify(payload, null, 2))
                              .then(() => { setCopiedDiag(true); window.setTimeout(() => setCopiedDiag(false), 2000); })
                              .catch(() => {});
                          }}
                        >
                          {copiedDiag ? 'Copiado' : 'Copiar JSON'}
                        </button>
                      )}
                    </div>
                    <ul className={styles.diagAxes}>
                      {diag.videoDiagnosticItems.map((item) => (
                        <li key={item.label} className={styles.diagVideoRow}>
                          <strong>{item.label}</strong>
                          <span>{item.value}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <p className={styles.diagAdvice}>
                  <b>Causa provável:</b> {diag.cause}<br />
                  <b>O que fazer:</b> {diag.action}
                </p>
                {!showForm && (
                  <button type="button" className="btn primary sm" onClick={() => setShowForm(true)}>
                    Ainda com problema? Abrir chamado
                  </button>
                )}
              </section>
            )}
            {formVisible && (
              <>
                <p className="small muted" style={{ margin: 0 }}>{reservationId
                  ? 'Descreva o que está acontecendo. Sua sessão continua ativa enquanto conversamos.'
                  : 'Conte para a equipe como podemos ajudar com o seu cadastro.'}</p>
                {reservationId && (
                  <div className="support-quick">
                    {QUICK.map((q) => <button key={q} type="button" className="btn sm" onClick={() => setText(q === 'Outro problema' ? '' : q)}>{q}</button>)}
                  </div>
                )}
                {reservationId && diag && (
                  <details className={styles.techNotice} role="note">
                    <summary>Dados técnicos enviados automaticamente (obrigatório nesta sessão)</summary>
                    <ul>
                      {diag.summaryLines.map((line) => <li key={line}>{line}</li>)}
                      <li>Nunca enviamos tokens, cookies, IP, SDP ou dados da PSN.</li>
                    </ul>
                  </details>
                )}
              </>
            )}
          </div>
        )}
        {ticket?.messages && !ticket.messages.some((m) => m.is_staff) && <p className="small dim" style={{ margin: 0 }}>Chamado recebido. A equipe responde aqui.</p>}
      </div>
      {formVisible && (
        <footer>
          {err && <Alert kind="error">{err}</Alert>}
          <div className="support-input">
            <textarea rows={2} maxLength={5000} value={text} aria-label="Mensagem ao suporte" placeholder={ticket ? 'Escreva uma mensagem…' : 'Descreva o problema…'}
              onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } }} />
            <button className="btn primary" onClick={send} disabled={busy || (!text.trim() && !(ticket && files.length > 0))} aria-label="Enviar"><Send size={16} /></button>
          </div>
          {!attachmentsEnabled ? (
            <p className="small dim" style={{ margin: '6px 0 0' }}>Anexos de imagem estão desativados no momento.</p>
          ) : remainingSlots > 0 ? (
            <div className={styles.attachRow}>
              <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp" multiple hidden onChange={onPickFiles} aria-label="Anexar imagens (PNG, JPEG ou WebP)" />
              <button type="button" className="btn sm" disabled={busy || files.length >= remainingSlots} onClick={() => fileInput.current?.click()}>
                <Paperclip size={13} aria-hidden /> Anexar imagem ({existingCount + files.length}/{MAX_FILES}, até 1 MB)
              </button>
            </div>
          ) : null}
          {files.length > 0 && (
            <ul className={styles.attachList}>
              {files.map((f, i) => (
                <li key={`${f.name}-${i}`} className={styles.attachChip}>
                  <span>{f.name}</span>
                  <button type="button" aria-label={`Remover ${f.name}`} onClick={() => setFiles(files.filter((_, idx) => idx !== i))}>
                    <X size={12} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </footer>
      )}
    </aside>
  );
}

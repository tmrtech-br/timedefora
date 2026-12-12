'use client';

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { api, ApiError, put } from '@/lib/api';
import { SpectatorSession, type ViewerStatus } from '@/lib/spectator-session';
import PublicStreamCard from '@/components/PublicStreamCard';
import type { PublicStreamChannel } from '@/components/PublicStream';

export type SpectatorState = {
  state: 'unavailable' | 'ineligible' | 'your_turn' | 'available' | 'player_opted_out';
  enabled: boolean;
  configured: boolean;
  broadcast_allowed: boolean;
  reason: string;
};

export type SpectatorHandle = { stop: () => void };
type Props = { reservationId: string; state?: SpectatorState; onSaved: () => void;
  onSavingChange: (saving: boolean) => void;
  publicStream: PublicStreamChannel; title: string; sharePath: string; canJoin: boolean };

/** Server gate is authoritative; public fallback has no private credentials. */
const SpectatorVideo = forwardRef<SpectatorHandle, Props>(function SpectatorVideo({
  reservationId, state, onSaved, onSavingChange, publicStream, title, sharePath, canJoin,
}, ref) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [allowed, setAllowed] = useState(state?.broadcast_allowed ?? true);
  const [status, setStatus] = useState<ViewerStatus>('idle');
  const [viewerError, setViewerError] = useState('');
  const video = useRef<HTMLVideoElement>(null);
  const controller = useRef<SpectatorSession | null>(null);
  const eligible = state?.configured === true && state.enabled && state.state === 'available' && !canJoin;
  useImperativeHandle(ref, () => ({ stop: () => controller.current?.stop() }), []);
  useEffect(() => {
    const session = new SpectatorSession(reservationId, {
      request: api,
      onStream: (stream) => { if (video.current) video.current.srcObject = stream; },
      onStatus: (next, message) => { setStatus(next); setViewerError(message ?? ''); },
    });
    controller.current = session;
    const hidden = () => { if (document.hidden) session.stop(); };
    const leaving = () => session.stop();
    document.addEventListener('visibilitychange', hidden);
    window.addEventListener('pagehide', leaving);
    return () => {
      session.stop(); controller.current = null;
      document.removeEventListener('visibilitychange', hidden);
      window.removeEventListener('pagehide', leaving);
    };
  }, [reservationId]);
  useEffect(() => { if (!eligible) controller.current?.stop(); }, [eligible]);
  useEffect(() => { setAllowed(state?.broadcast_allowed ?? true); }, [state?.broadcast_allowed]);
  async function change(value: boolean) {
    if (saving) return;
    setSaving(true); onSavingChange(true); setError('');
    try {
      await put(`/reservations/${reservationId}/spectator-preference`, { allowed: value });
      setAllowed(value); onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível salvar sua escolha.');
    } finally { setSaving(false); onSavingChange(false); }
  }
  return <>
  {state?.configured && <section className="card small" aria-labelledby="spectator-title">
    <h3 id="spectator-title">Modo Espectador</h3>
    <p role="status">{canJoin || state.state === 'your_turn'
      ? 'Chegou sua vez. Entre para jogar.'
      : state.state === 'player_opted_out' ? 'O jogador escolheu não transmitir esta partida.'
      : eligible ? (status === 'watching' ? 'Assistindo à partida. Sem áudio e sem comandos.'
        : status === 'connecting' ? 'Conectando à partida…' : 'Você pode assistir enquanto aguarda.')
      : 'A transmissão da partida está indisponível no momento.'}</p>
    {eligible && <>
      <video ref={video} autoPlay muted playsInline aria-label="Vídeo da partida, somente espectador"
        style={{ width: '100%', display: status === 'watching' ? 'block' : 'none' }} />
      <div className="row">
        <button className="btn" disabled={status === 'connecting' || status === 'watching'}
          onClick={() => { void controller.current?.start(); }}>Assistir à partida</button>
        <button className="btn" disabled={status !== 'connecting' && status !== 'watching'}
          onClick={() => controller.current?.stop()}>Parar de assistir</button>
      </div>
    </>}
    {viewerError && <p role="alert">{viewerError}</p>}
    <label className="row">
      <input type="checkbox" checked={allowed} disabled={saving}
        onChange={(event) => { void change(event.target.checked); }} />
      <span>Permitir que pessoas na fila assistam à minha partida</span>
    </label>
    <p className="dim">Sua escolha vale para esta reserva. Você pode desmarcar para não transmitir.</p>
    {error && <p role="alert">{error}</p>}
  </section>}
  {(!eligible || status === 'error') && <PublicStreamCard className="waiting-card-live"
    title={title} channel={publicStream} sharePath={sharePath} />}
  </>;
});
export default SpectatorVideo;

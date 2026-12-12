'use client';

import { useEffect, useState } from 'react';
import { ApiError, put } from '@/lib/api';

export type SpectatorState = {
  state: 'unavailable' | 'ineligible' | 'your_turn';
  enabled: boolean;
  configured: boolean;
  broadcast_allowed: boolean;
  reason: string;
};

/** Private media stays blocked until the server can attest safe content. */
export default function SpectatorVideo({ reservationId, state, onSaved }: {
  reservationId: string; state?: SpectatorState; onSaved: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [allowed, setAllowed] = useState(state?.broadcast_allowed ?? true);
  useEffect(() => { setAllowed(state?.broadcast_allowed ?? true); }, [state?.broadcast_allowed]);
  if (!state?.configured) return null;
  async function change(value: boolean) {
    if (saving) return;
    setSaving(true); setError('');
    try {
      await put(`/reservations/${reservationId}/spectator-preference`, { allowed: value });
      setAllowed(value); onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível salvar sua escolha.');
    } finally { setSaving(false); }
  }
  return <section className="card small" aria-labelledby="spectator-title">
    <h3 id="spectator-title">Modo Espectador</h3>
    <p role="status">{state.state === 'your_turn'
      ? 'Chegou sua vez. Entre para jogar.'
      : 'A transmissão da partida está indisponível no momento.'}</p>
    <label className="row">
      <input type="checkbox" checked={allowed} disabled={saving}
        onChange={(event) => { void change(event.target.checked); }} />
      <span>Permitir que pessoas na fila assistam à minha partida</span>
    </label>
    <p className="dim">Sua escolha vale para esta reserva. Você pode desmarcar para não transmitir.</p>
    {error && <p role="alert">{error}</p>}
  </section>;
}

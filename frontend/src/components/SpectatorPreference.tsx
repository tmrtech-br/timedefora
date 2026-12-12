'use client';
import { useEffect, useId, useState } from 'react';
import { ApiError, put } from '@/lib/api';

/** Same player choice in the waiting room and during the active console session. */
export default function SpectatorPreference({ reservationId, allowed, onSaved, onSavingChange }: {
  reservationId: string; allowed: boolean; onSaved: () => void;
  onSavingChange?: (saving: boolean) => void;
}) {
  const description = useId();
  const [value, setValue] = useState(allowed);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { setValue(allowed); }, [allowed]);
  async function change(next: boolean) {
    if (saving) return;
    setSaving(true); setError(''); onSavingChange?.(true);
    try {
      await put(`/reservations/${reservationId}/spectator-preference`, { allowed: next });
      setValue(next); onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível salvar sua escolha.');
    } finally { setSaving(false); onSavingChange?.(false); }
  }
  return <div className="stack small">
    <label className="row">
      <input type="checkbox" checked={value} disabled={saving} aria-describedby={description}
        onChange={(event) => { void change(event.target.checked); }} />
      <span>Permitir que pessoas na fila assistam ao vídeo do meu console PS5</span>
    </label>
    <div id={description} className="dim">
      <p>Somente o vídeo que o PS5 envia na sessão poderá ser transmitido a pessoas na fila.
        Não capturamos nem transmitimos a tela, o navegador ou a câmera do seu dispositivo.
        Os espectadores não recebem áudio nem comandos do console.</p>
      <p>Você pode desmarcar a qualquer momento, inclusive durante a partida. Ao desmarcar,
        interrompemos a transmissão da partida e exibimos a transmissão pública cadastrada para o jogo,
        se houver. Sem transmissão cadastrada, permanece o estado da sala de espera.</p>
      <p>Telas sensíveis não são conteúdo autorizado para a fila. A proteção de tela precisa estar ligada:
        ao detectar troca de perfil, menu do sistema, notificação ou chat, buscamos cortar o vídeo
        e exibir a transmissão cadastrada. A detecção tem limites e pode falhar ou demorar;
        não há garantia de identificar toda tela sensível. Sem proteção válida, a fila recebe a transmissão cadastrada.</p>
      <p>Registramos e mantemos identificadores, datas e resultados de tentativas de espectadores para segurança.
        Não gravamos o vídeo. O prazo de retenção desses registros e os termos de uso estão em validação
        e precisam ser definidos antes da liberação.</p>
    </div>
    {saving && <p role="status">Salvando sua escolha…</p>}
    {error && <p role="alert">{error}</p>}
  </div>;
}

'use client';
import { useEffect, useState } from 'react';
import { Info } from 'lucide-react';
import { ApiError, put } from '@/lib/api';
import { ModalShell, Switch } from '@/components/ui';
import styles from './SpectatorPreference.module.css';

/** Same player choice in the waiting room and during the active console session. */
export default function SpectatorPreference({ reservationId, allowed, onSaved, onSavingChange }: {
  reservationId: string; allowed: boolean; onSaved: () => void;
  onSavingChange?: (saving: boolean) => void;
}) {
  const [informationOpen, setInformationOpen] = useState(false);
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
    <Switch className={styles.preference} checked={value} disabled={saving}
      label="Permitir que pessoas na fila assistam ao vídeo do meu console PS5"
      onChange={(next) => { void change(next); }} />
    <button type="button" className={`btn ${styles.information}`} onClick={() => setInformationOpen(true)}>
      <Info size={14} aria-hidden="true" />Ler informações
    </button>
    {informationOpen && <ModalShell title="Modo Espectador" compact showCloseButton={false} allowEscape
      onClose={() => setInformationOpen(false)}>
    <div onKeyDown={(event) => {
      if (event.key !== 'Tab') return;
      const stops = event.currentTarget.querySelectorAll<HTMLElement>('[tabindex="0"], button');
      const first = stops[0];
      const last = stops[stops.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }}>
    <div className={styles.paragraphs} tabIndex={0} role="region" aria-label="Informações sobre o Modo Espectador">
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
    <div className={styles.actions}>
      <button type="button" className="btn primary" onClick={() => setInformationOpen(false)}>Entendi!</button>
    </div>
    </div>
    </ModalShell>}
    {saving && <p role="status">Salvando sua escolha…</p>}
    {error && <p role="alert">{error}</p>}
  </div>;
}

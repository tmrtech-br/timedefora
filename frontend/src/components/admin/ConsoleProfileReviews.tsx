'use client';
import { useEffect, useRef, useState } from 'react';
import { Alert, Field, Loading } from '@/components/ui';
import { BusyButton } from '@/components/busy/Busy';
import ConsoleProfileStatus from '@/components/ConsoleProfileStatus';
import { ApiError, get, post } from '@/lib/api';
import { normalizeProfileName, rejectionReasonError, type ConsoleProfileState } from '@/lib/consoleProfile';
import styles from '@/components/consoleProfile.module.css';

type Entry = { id: string; name: string; code: string; data: ConsoleProfileState };

// A validação conta pontos Unicode como a API; Field não deve impor um limite UTF-16.
function RejectionReasonInput(props: React.ComponentProps<'textarea'>) { return <textarea {...props} />; }

function ProfileReview({ entry, onDone }: { entry: Entry; onDone: () => Promise<void> }) {
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sending, setSending] = useState<'' | 'aprovar' | 'recusar'>('');
  const saving = useRef(false);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState('');
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState('');
  const [attempted, setAttempted] = useState(false);
  const profile = entry.data.profile!;

  async function review(action: 'aprovar' | 'recusar') {
    if (action === 'recusar') setAttempted(true);
    if ((action === 'aprovar' ? !confirmed : !!rejectionReasonError(reason)) || stale || saving.current || profile.version !== entry.data.version) return;
    saving.current = true; setBusy(true); setSending(action); setError('');
    try {
      await post(`/admin/consoles/${entry.id}/profile/review`, { profile_id: profile.id, version: entry.data.version, action,
        ...(action === 'recusar' ? { reason: normalizeProfileName(reason) } : action === 'aprovar' ? { name_unique_attested: confirmed } : {}) });
      await onDone();
    } catch (err) {
      if (err instanceof ApiError && err.code === 'stale_profile') setStale(true);
      else setError('Não foi possível analisar o perfil. Recarregue a fila e confira o cadastro.');
    } finally { saving.current = false; setBusy(false); setSending(''); }
  }
  return <article className={`card stack ${styles.panel}`} aria-label={`Perfil de ${entry.name}`}>
    <h3>{entry.name} · {entry.code}</h3>
    <ConsoleProfileStatus data={entry.data} />
    <dl><dt>Nome na barra do console</dt><dd>{profile.display_name}</dd>
      <dt>Nome na PSN (Online ID)</dt><dd>{profile.psn_online_id}</dd></dl>
    {error && <Alert inline kind="error">{error}</Alert>}
    {stale && <Alert inline kind="warn">O perfil mudou. Recarregue a fila antes de analisar novamente.</Alert>}
    <label className={styles.confirmation}><input type="checkbox" checked={confirmed} disabled={busy || stale}
      onChange={(e) => setConfirmed(e.target.checked)} />Conferi na bancada os dois nomes e que o nome é exclusivo no console</label>
    <div className="row"><BusyButton busy={sending === 'aprovar'} busyLabel="Aprovando…" className="btn primary" disabled={!confirmed || busy || stale || profile.version !== entry.data.version}
      onClick={() => void review('aprovar')}>Aprovar perfil para teste</BusyButton>
      <button className="btn" disabled={busy || stale || profile.version !== entry.data.version}
        onClick={() => { setRejecting(true); setAttempted(false); }}>Recusar perfil</button></div>
    {rejecting && <form className="stack" noValidate onSubmit={(event) => { event.preventDefault(); void review('recusar'); }}>
      <Field label="Motivo da recusa" required hint="Explique ao proprietário o que corrigir. De 10 a 1000 caracteres."
        error={attempted ? rejectionReasonError(reason) : undefined}>
        <RejectionReasonInput rows={4} value={reason} disabled={busy || stale} onChange={(event) => setReason(event.target.value)} />
      </Field>
      <div className="row"><BusyButton busy={sending === 'recusar'} busyLabel="Recusando…" type="submit" className="btn" disabled={busy || stale || profile.version !== entry.data.version}>Confirmar recusa</BusyButton>
        <button className="btn" type="button" disabled={busy} onClick={() => setRejecting(false)}>Cancelar recusa</button></div>
    </form>}
  </article>;
}

export default function ConsoleProfileReviews() {
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const loading = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  // F2A não possui endpoint agregado: busca explícita, concorrência limitada e sem polling por aparelho.
  async function load() {
    if (loading.current) return;
    loading.current = true; setBusy(true); setError(''); setEntries(null);
    try {
      const consoles = await get<{ id: string; name: string; code: string; platform_code: string }[]>('/admin/consoles');
      const candidates = consoles.filter((c) => ['PS4', 'PS5'].includes(c.platform_code));
      const found: Entry[] = [];
      let next = 0;
      let failed = 0;
      await Promise.all(Array.from({ length: Math.min(4, candidates.length) }, async () => {
        while (next < candidates.length && mounted.current) {
          const c = candidates[next++];
          try {
            const data = await get<ConsoleProfileState>(`/admin/consoles/${c.id}/profile`);
            if (data.profile?.state === 'proposto') found.push({ ...c, data });
          } catch { failed++; }
        }
      }));
      if (mounted.current) {
        setEntries(found.sort((a, b) => a.name.localeCompare(b.name, 'pt-BR')));
        if (failed) setError('Não foi possível consultar todos os perfis. A fila está incompleta; tente recarregar.');
      }
    } catch {
      if (mounted.current) setError('Não foi possível carregar a fila de perfis. Tente novamente.');
    } finally {
      loading.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return <section className={`card stack ${styles.panel}`} aria-label="Fila de perfis do console">
    <div className="spread">
      <h2 style={{ margin: 0 }}>Perfis para aprovação</h2>
      <button
        type="button"
        className="btn"
        disabled={busy}
        onClick={() => void load()}
        style={{ height: 'auto', minHeight: 38, paddingBlock: 6 }}
      >
        Recarregar fila de perfis
      </button>
    </div>
    {busy && <Loading label="Carregando perfis…" />}
    {error && <Alert inline kind="error">{error}</Alert>}
    {entries === null && !busy && !error && <p className="small muted" style={{ margin: 0 }}>Carregue a fila para conferir as propostas de perfil.</p>}
    {entries?.length === 0 && !error && <p role="status" style={{ margin: 0 }}>Nenhum perfil aguardando aprovação.</p>}
    {entries?.map((entry) => <ProfileReview key={`${entry.id}:${entry.data.version}`} entry={entry} onDone={load} />)}
  </section>;
}

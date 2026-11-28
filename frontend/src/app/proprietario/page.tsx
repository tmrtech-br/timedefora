'use client';

import { useEffect, useState } from 'react';
import RequireAuth from '@/components/RequireAuth';
import OwnerInventory from '@/components/OwnerInventory';
import { Alert, Switch } from '@/components/ui';
import { get, post, setViewOwner } from '@/lib/api';
import { Field } from '@/components/ui';
import { useAuth } from '@/lib/auth';

type Terms = { id: string; version: string; body: string; accepted_at: string | null };

type OwnerRow = { id: string; username: string; full_name: string; email: string };

/** Superadministrador: escolhe um proprietário e vê o portal dele (somente leitura). */
function SuperadminOwnerView() {
  const [owners, setOwners] = useState<OwnerRow[] | null>(null);
  const [selected, setSelected] = useState('');
  const [ready, setReady] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    get<OwnerRow[]>('/admin/users?role=owner').then(setOwners).catch((cause: Error) => setError(cause.message));
    return () => setViewOwner(null);
  }, []);
  useEffect(() => {
    setViewOwner(selected || null);
    setReady(selected);
  }, [selected]);
  return <section aria-labelledby="owner-title">
    <h1 id="owner-title">Portal do proprietário</h1>
    <div className="owner-view-bar">
      <Field label="Visualizar como proprietário"><select value={selected} onChange={(e) => { setReady(''); setSelected(e.target.value); }}>
        <option value="">Selecione o proprietário</option>
        {owners?.map((o) => <option key={o.id} value={o.id}>{o.full_name || o.username} · {o.email}</option>)}
      </select></Field>
      <p>Visualização da equipe (superadministrador): você vê as telas como o proprietário escolhido. Alterações ficam bloqueadas — apenas o proprietário edita.</p>
    </div>
    {error && <Alert kind="error">{error}</Alert>}
    {owners && !owners.length && <Alert kind="info">Nenhum proprietário cadastrado.</Alert>}
    {ready && <OwnerInventory key={ready} />}
  </section>;
}

function OwnerPortal() {
  const { me } = useAuth();
  const isOwner = me?.roles.includes('owner') === true;
  const [terms, setTerms] = useState<Terms>();
  const [accepted, setAccepted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!isOwner) return;
    let active = true;
    get<Terms>('/owner/terms').then((value) => {
      if (active) setTerms(value);
    }).catch((cause: Error) => {
      if (active) setError(cause.message);
    });
    return () => { active = false; };
  }, [isOwner]);

  async function accept() {
    if (!terms || !accepted || busy) return;
    setBusy(true);
    setError('');
    try {
      await post('/owner/enrollment', { policy_version_id: terms.id, accepted: true });
      setTerms(await get<Terms>('/owner/terms'));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Erro ao registrar o aceite.');
    } finally {
      setBusy(false);
    }
  }

  if (!isOwner && me?.roles.includes('superadmin')) return <SuperadminOwnerView />;
  if (!isOwner) return <Alert kind="error">Disponível para contas de proprietário.</Alert>;
  return (
    <section aria-labelledby="owner-title">
      <h1 id="owner-title">Portal do proprietário</h1>
      {error && <Alert kind="error">{error}</Alert>}
      {!terms && !error && <p role="status">Carregando termos…</p>}
      {terms && !terms.accepted_at && (
        <form className="card" onSubmit={(event) => { event.preventDefault(); void accept(); }}>
          <h2>Termos do proprietário</h2>
          <p>Versão {terms.version}</p>
          <p style={{ whiteSpace: 'pre-line' }}>{terms.body.trim()}</p>
          <p><Switch label="Li e aceito os termos do proprietário." checked={accepted} onChange={setAccepted} /></p>
          <button type="submit" className="btn" disabled={!accepted || busy}>{busy ? 'Salvando…' : 'Confirmar aceite'}</button>
        </form>
      )}
      {terms?.accepted_at && <OwnerInventory />}
    </section>
  );
}

export default function OwnerPage() {
  return <RequireAuth><OwnerPortal /></RequireAuth>;
}

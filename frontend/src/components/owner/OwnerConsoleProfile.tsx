'use client';
import { useRef, useState } from 'react';
import { Alert, Field, Loading } from '@/components/ui';
import ConsoleProfileStatus from '@/components/ConsoleProfileStatus';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { normalizeProfileName, profileNameError, type ConsoleProfile, type ConsoleProfileState } from '@/lib/consoleProfile';
import type { OwnerConsole, PsnAccount } from './shared';
import styles from '@/components/consoleProfile.module.css';
import { OwnerActionRecovery } from './OwnerActionRecovery';
import ProfileTutorial, { ProfileLocked, ProfileMark } from './ProfileTutorial';
import { BusyButton } from '@/components/busy/Busy';

// Field injeta id/aria/required; validação própria conta pontos Unicode, como a API,
// sem o limite nativo em unidades UTF-16 nem um contador incorreto para emojis.
function ProfileNameInput(props: React.ComponentProps<'input'>) { return <input {...props} />; }

export default function OwnerConsoleProfile({ console: c, accounts, blockReason = '', onSaved }: {
  console: OwnerConsole; accounts: PsnAccount[] | null;
  /** Motivo pelo qual o preenchimento está bloqueado (vazio = liberado). O servidor também recusa. */
  blockReason?: string; onSaved?: () => void;
}) {
  const path = `/owner/consoles/${c.id}/profile`;
  const state = useApi<ConsoleProfileState>(path);
  const [editing, setEditing] = useState(false);
  const [displayName, setDisplayName] = useState('');
  const [onlineId, setOnlineId] = useState('');
  const [accountId, setAccountId] = useState('');
  const [attempted, setAttempted] = useState(false);
  const [busy, setBusy] = useState(false);
  const saving = useRef(false);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState('');
  const [saved, setSaved] = useState(false);
  const eligible = accounts?.filter((a) => a.status === 'linked' && a.sony_tested !== false && (!a.agent_id || a.agent_id === c.agent_id)) ?? [];

  async function reload() {
    const result = await state.refresh();
    if (result?.ok) { setStale(false); setEditing(false); setError(''); setSaved(false); }
  }
  function edit() {
    const linked = c.owner_requested_psn_account_id ?? c.psn_account_id;
    const chosen = eligible.some((a) => a.id === linked) ? linked! : eligible.length === 1 ? eligible[0].id : '';
    setDisplayName(state.data?.profile?.display_name ?? '');
    // O Online ID já veio do vínculo Sony: sugerimos o valor, e a pessoa confere antes de enviar.
    setOnlineId(state.data?.profile?.psn_online_id ?? eligible.find((a) => a.id === chosen)?.online_id ?? '');
    setAccountId(chosen);
    setAttempted(false); setError(''); setSaved(false); setEditing(true);
  }
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setAttempted(true);
    if (saving.current || stale || blockReason || !state.data || profileNameError(displayName) || profileNameError(onlineId) || !eligible.some((a) => a.id === accountId)) return;
    saving.current = true; setBusy(true); setError(''); setErrorCode(''); setSaved(false);
    try {
      const profile = await post<ConsoleProfile>(path, {
        display_name: normalizeProfileName(displayName), psn_online_id: normalizeProfileName(onlineId), psn_account_id: accountId,
        expected_version: state.data.version,
      });
      // O POST devolve a nova versão; conflitos externos continuam exigindo recarga explícita.
      state.setData({ ...state.data, profile, version: profile.version });
      setEditing(false); setSaved(true); onSaved?.();
    } catch (err) {
      setErrorCode(err instanceof ApiError ? err.code : '');
      if (err instanceof ApiError && err.code === 'stale_profile') setStale(true);
      else if (err instanceof ApiError && ['owner_terms_outdated', 'sony_not_tested', 'psapp_not_linked'].includes(err.code)) setError(err.message);
      else setError('Não foi possível enviar o perfil. Confira o vínculo PSN e tente novamente.');
    } finally { saving.current = false; setBusy(false); }
  }

  // Card 525: com a exigência desligada o card não aparece. Ligada (inclusive no prazo de adequação), ou sem resposta
  // do servidor, continua na tela: é nela que o perfil que o envio exige é preenchido.
  if (!state.error && !state.data?.requirement_enabled) return null;
  return <section className={`card stack ${styles.panel}`} aria-label="Perfil do console">
    <h3>Perfil do console</h3>
    {state.loading && <Loading />}
    {state.error && <Alert inline kind="error">Não foi possível carregar o perfil. Tente recarregar.</Alert>}
    {error && <Alert inline kind="error"><div className="stack"><span>{error}</span><OwnerActionRecovery code={errorCode} /></div></Alert>}
    {stale && <Alert inline kind="warn">O perfil mudou. Recarregue o perfil antes de enviar novamente.</Alert>}
    {saved && <p role="status">Perfil enviado para aprovação da equipe.</p>}
    {blockReason && state.data && !state.error && <ProfileLocked reason={blockReason} />}
    <fieldset className="card-lock stack" disabled={!!blockReason}>
    {state.data && !state.error && <>
      <div className={state.data.profile ? 'owner-data' : 'stack'}>
        <ConsoleProfileStatus data={state.data} />
        {state.data.profile && <dl className="kv"><dt>Nome na barra do console</dt><dd>{state.data.profile.display_name}</dd>
          <dt>Nome na PSN (Online ID)</dt><dd>{state.data.profile.psn_online_id}</dd></dl>}
      </div>
      {(editing || !state.data.profile) && <ProfileTutorial platform={c.platform_code} />}
      {editing &&
        <form className="stack" noValidate onSubmit={submit}>
          <p className="small">O nome deve ser EXCLUSIVO no console: nenhum outro perfil pode ter o mesmo nome. A equipe confere antes de aprovar.</p>
          <Field label="Nome na barra do console" help="É o nome do perfil mostrado no topo da tela inicial do console." mark={<ProfileMark n={1} />} required hint={c.platform_code === 'PS4'
            ? 'Copie exatamente como aparece no canto superior da tela inicial do PS4. Até 80 caracteres.'
            : 'Copie exatamente como aparece no canto superior da tela inicial do PS5. Até 80 caracteres.'}
            error={attempted ? profileNameError(displayName) : undefined}>
            <ProfileNameInput value={displayName} disabled={busy} onChange={(e) => setDisplayName(e.target.value)} />
          </Field>
          <Field label="Nome na PSN (Online ID)" help="É o apelido público da conta na PlayStation Network." mark={<ProfileMark n={2} />} required hint="Informe o Online ID da conta PSN usada neste perfil. Até 80 caracteres."
            error={attempted ? profileNameError(onlineId) : undefined}>
            <ProfileNameInput value={onlineId} disabled={busy} onChange={(e) => setOnlineId(e.target.value)} />
          </Field>
          <Field label="Conta PSN do perfil" help="Conta já vinculada que corresponde a este perfil." required error={attempted && !eligible.some((a) => a.id === accountId) ? 'Selecione uma conta PSN conectada para este console.' : undefined}>
            <select value={accountId} disabled={busy} onChange={(e) => setAccountId(e.target.value)}>
              <option value="">Selecione a conta conectada</option>{eligible.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
            </select>
          </Field>
          {!eligible.length && <p className="small">Conclua o login Sony da conta PSN para enviar o perfil.</p>}
          <div className="row"><BusyButton shared busy={busy} busyLabel="Enviando…" type="submit" className="btn primary" disabled={busy || stale || !!state.error || !!blockReason}>Enviar perfil para aprovação</BusyButton>
            <button type="button" className="btn" disabled={busy} onClick={() => setEditing(false)}>Cancelar edição do perfil</button></div>
        </form>}
    </>}
    <div className="row">
      {state.data && !state.error && !editing && <button type="button" className="btn" disabled={!!blockReason} title={blockReason || undefined} onClick={edit}>{state.data.profile ? 'Editar perfil' : 'Cadastrar perfil'}</button>}
      <button type="button" className="btn" disabled={busy || state.loading} onClick={() => void reload()}>Recarregar perfil</button>
    </div>
    </fieldset>
  </section>;
}

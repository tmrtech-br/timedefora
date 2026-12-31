'use client';
import { useRef, useState } from 'react';
import { Alert, Field, Modal } from '@/components/ui';
import ImpedimentList, { type Impediment } from './ImpedimentList';
import { ApiError, get, post } from '@/lib/api';
import styles from './AccountDeletion.module.css';
import settingsStyles from '../app/configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';

type Eligibility = { eligible: boolean; impediments: Impediment[]; has_password: boolean;
  mfa_required: boolean; retention_notice: string; protocol: string | null; owned_consoles?: string[] };

/** `restricted` (card 655): sem aceite dos termos, vira só um link e as pendências são resolvidas pelo suporte. */
export default function AccountDeletion({ onDefinePassword, closeLabel = 'Voltar ao perfil', restricted = false }:
  { onDefinePassword: () => void; closeLabel?: string; restricted?: boolean }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Eligibility | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const key = useRef('');
  const submitting = useRef(false);
  const consoles = data?.owned_consoles ?? [];
  function close() { if (!busy) { setOpen(false); setPassword(''); setCode(''); } }
  async function show() {
    setOpen(true); setBusy(true); setError(''); setData(null);
    setPassword(''); setCode(''); setConfirmed(false); key.current = crypto.randomUUID();
    try { setData(await get<Eligibility>('/me/deletion-eligibility')); }
    catch (e) { setError(e instanceof ApiError ? e.message : 'Não foi possível consultar os impedimentos. Tente novamente.'); }
    finally { setBusy(false); }
  }
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current || !data) return;
    submitting.current = true; setBusy(true); setError('');
    try {
      const result = await post<{ protocol: string }>('/me/deletion', {
        current_password: password, mfa_code: code, confirmed, idempotency_key: key.current,
      });
      // A API já revogou as sessões e limpou os cookies. A navegação completa
      // descarta também o perfil mantido na memória do AuthProvider.
      window.location.assign(`/conta-excluida?protocolo=${encodeURIComponent(result.protocol)}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível concluir a solicitação. Tente novamente.');
      if (e instanceof ApiError && e.code === 'deletion_blocked') setData((current) => current && ({ ...current,
        eligible: false, impediments: e.data.impediments as Impediment[], protocol: String(e.data.protocol) }));
    } finally { setPassword(''); setCode(''); setBusy(false); submitting.current = false; }
  }
  const modal = open && <Modal title="Excluir minha conta" onClose={close} allowEscape compact>
      <form className={styles.form} onSubmit={(event) => void submit(event)} aria-busy={busy}>
        {busy && !data && <p role="status">Consultando impedimentos…</p>}
        {error && <Alert kind="error">{error}</Alert>}
        {data && <>
          <p className={styles.notice}>{data.retention_notice}</p>
          {consoles.length > 0 && <Alert kind="info">{consoles.length === 1
            ? 'Seu console será retirado do ar e excluído'
            : `Seus ${consoles.length} consoles serão retirados do ar e excluídos`} ({consoles.join(', ')}).</Alert>}
          {data.impediments.length > 0 && <div role="status">
            <p><strong>A conclusão está bloqueada.</strong> Você pode registrar o pedido para acompanhamento. Não haverá cancelamento nem estorno automático.</p>
            <ImpedimentList impediments={data.impediments} guided supportOnly={restricted} />
            <p>Após resolver as pendências, volte aqui e confirme a operação novamente.</p>
          </div>}
          {data.protocol && <p role="status">Protocolo: <strong>{data.protocol}</strong></p>}
          {!data.has_password ? <>
            <Alert kind="info">Contas que usam somente Google precisam definir uma senha antes de solicitar a exclusão.</Alert>
            <button type="button" className="btn" onClick={() => { setOpen(false); onDefinePassword(); }}>Definir senha</button>
          </> : <>
            <Field label="Senha atual" required><input type="password" autoComplete="current-password" maxLength={128} required value={password} disabled={busy} onChange={(e) => setPassword(e.target.value)} /></Field>
            {data.mfa_required && <Field label="Código de dois fatores ou de recuperação" required hint="O código de recuperação só pode ser usado uma vez.">
              <input autoComplete="one-time-code" maxLength={20} required value={code} disabled={busy} onChange={(e) => setCode(e.target.value)} />
            </Field>}
            <label className={`${settingsStyles.switchRow} ${styles.confirm}`}><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={confirmed} disabled={busy} required onChange={(e) => setConfirmed(e.target.checked)} /><span>Li o aviso de retenção e confirmo que desejo excluir minha conta.</span></label>
            <BusyButton type="submit" className="btn danger" busy={busy} busyLabel="Enviando…" disabled={busy || !confirmed || !password || (data.mfa_required && !code)}>
              {data.impediments.length ? 'Registrar pedido para acompanhamento' : 'Confirmar exclusão e sair'}
            </BusyButton>
          </>}
        </>}
        <button type="button" className="btn" disabled={busy} onClick={close}>{closeLabel}</button>
      </form>
    </Modal>;
  if (restricted) return <>
    <button type="button" className="link-purple" onClick={() => void show()}>Excluir minha conta</button>
    {modal}
  </>;
  return <section className={`card stack ${styles.card}`} aria-labelledby="account-deletion-title">
    <h2 id="account-deletion-title">Exclusão da conta</h2>
    <p className="small dim">Encerre seu acesso e remova os dados do perfil. Registros de obrigações legais e contratuais são preservados com acesso restrito.</p>
    <div><button type="button" className="btn danger" onClick={() => void show()}>Excluir minha conta</button></div>
    {modal}
  </section>;
}

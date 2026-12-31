'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import LimitedScroll from '@/components/LimitedScroll';
import RequireAuth from '@/components/RequireAuth';
import { useConfirm } from '@/components/admin/common';
import { BusyButton, BusyControl } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import DigitCodeField from '@/components/DigitCodeField';
import QrCode from '@/components/QrCode';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, Empty, Field, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, del, get, post, put } from '@/lib/api';
import { canManageMfa, useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { describeDevice } from '@/lib/device';
import { DATA_REQUEST_STATUS, dateTime } from '@/lib/format';
import styles from './settings.module.css';
import { SettingsMfaRecovery } from '@/components/owner/OwnerActionRecovery';

type Prefs = { email_queue_updates: boolean; email_reminders: boolean; email_marketing: boolean; in_app_enabled: boolean; reminder_minutes: number[] };
type Sess = { id: string; ip: string; user_agent: string; created_at: string; last_seen_at: string; current: boolean };
type DR = { id: string; request_type: string; status: string; created_at: string; resolution: string | null };
const DR_LABEL: Record<string, string> = { access: 'Acesso aos meus dados', rectification: 'Correção dos meus dados', deletion: 'Exclusão da conta', portability: 'Portabilidade dos dados', consent_revocation: 'Revogação de consentimento' };
const DR_HELP: Record<string, string> = {
  access: 'Pede à equipe informações sobre os dados que temos sobre você.',
  rectification: 'Pede a correção de um dado errado. Diga qual nos detalhes.',
  deletion: 'A exclusão é feita no seu perfil e pede a senha atual (e o código de dois fatores, se estiver ativado). Registros sujeitos à retenção são preservados.',
  portability: 'Pede seus dados para levar a outro serviço.',
  consent_revocation: 'Retira uma autorização que você deu antes. Diga qual nos detalhes.',
};
const NOTIFICATION_OPTIONS = [
  ['in_app_enabled', 'Notificações no site'],
  ['email_reminders', 'E-mails de lembrete antes da sua vez'],
  ['email_queue_updates', 'E-mails de mudança na fila'],
  ['email_marketing', 'Novidades e promoções (opcional)'],
] as const;

function NotificationSwitch({ label, checked, disabled, busy, onChange }: { label: string; checked: boolean; disabled: boolean; busy: boolean; onChange: (checked: boolean) => void }) {
  return <label className={styles.switchRow}>
    <span>{label}</span>
    <BusyControl busy={busy} label="Salvando…" before>{(working) => <input type="checkbox" role="switch" className={`switch ${styles.toggle}`} checked={checked} disabled={disabled || working} onChange={(event) => onChange(event.target.checked)} />}</BusyControl>
  </label>;
}

function Config() {
  const { me, refresh } = useAuth();
  const [returnToOwner, setReturnToOwner] = useState(false);
  const [returnToBanking, setReturnToBanking] = useState<string | null>(null);
  useEffect(() => {
    const proximo = new URLSearchParams(window.location.search).get('proximo');
    setReturnToOwner(proximo === '/proprietario');
    setReturnToBanking(
      proximo === '/streamer#recebimento' || proximo === '/proprietario#recebimento' || proximo === '/recebimentos'
        ? proximo
        : null,
    );
  }, []);
  const prefs = useApi<Prefs>('/me/notification-preferences');
  const sessions = useApi<Sess[]>('/me/sessions');
  const drs = useApi<DR[]>('/me/data-requests');
  const isOwnerOrStaff = Boolean(me && (me.roles.includes('owner') || me.roles.some((r) => ['operator', 'admin', 'superadmin'].includes(r))));
  const shouldProbeStreamer = Boolean(me && !isOwnerOrStaff && me.email_verified && me.is_streamer !== false);
  const streamerAccess = useApi<{ linked?: boolean; status?: string }>(shouldProbeStreamer ? '/streamer/access' : null);
  const linkedStreamer = Boolean(
    me?.is_streamer === true || (streamerAccess.data?.linked === true && streamerAccess.data?.status !== 'archived'),
  );
  const mfaAllowed = canManageMfa(me, linkedStreamer);
  const isStreamerOnlyMfa = Boolean(linkedStreamer && !isOwnerOrStaff);
  const { isActing, act } = useActing();
  // Qual chave gira (card 506); enquanto salva, todas ficam travadas.
  const [savingPref, setSavingPref] = useState('');
  const savingPrefs = isActing('prefs');
  const [sure, confirmation] = useConfirm();
  const [mfa, setMfa] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [code, setCode] = useState('');
  const [recovery, setRecovery] = useState<string[]>([]);
  const [mfaError, setMfaError] = useState<ApiError | null>(null);
  const [dr, setDr] = useState({ request_type: 'access', details: '' });
  const run = async (fn: () => Promise<unknown>, message: string, kind: 'ok' | 'info' = 'ok') => {
    setMfaError(null);
    try {
      await fn();
      toast(kind, message);
    } catch (error) {
      if (error instanceof ApiError && ['mfa_locked', 'recent_login_required', 'mfa_required'].includes(error.code)) setMfaError(error);
      toast('error', error instanceof ApiError ? error.message : 'Não foi possível concluir a ação.');
    }
  };
  const savePrefs = (key: string, patch: Partial<Prefs>) => act('prefs', async () => {
    setSavingPref(key);
    await run(async () => prefs.setData(await put<Prefs>('/me/notification-preferences', patch)), 'Preferências salvas.');
  });
  const exportData = () => act('export', async () => {
    try {
      const data = await get('/me/export');
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
      const a = document.createElement('a'); a.href = url; a.download = 'meus-dados-timedefora.json'; a.click(); URL.revokeObjectURL(url);
    } catch (error) {
      toast('error', error instanceof ApiError ? error.message : 'Não foi possível baixar seus dados. Tente novamente.');
    }
  });
  async function sendRequest() {
    if (dr.request_type === 'deletion') { window.location.assign('/perfil#account-deletion-title'); return; }
    await act('dsr', () => run(async () => { await post('/me/data-requests', dr); setDr({ ...dr, details: '' }); drs.reload(); }, 'Solicitação registrada.'));
  }
  const confirmMfa = () => act('mfa-confirm', () => run(async () => {
    const r = await post<{ recovery_codes: string[] }>('/me/mfa/confirm', { code });
    setRecovery(r.recovery_codes);
    setMfa(null);
    setCode('');
    await refresh();
  }, 'Autenticação em dois fatores ativada.'));
  if (!me) return null;
  const p = prefs.data;
  return (
    <div className="stack">
      <PageHeader title="Configurações" subtitle="Notificações, segurança e privacidade." />
      <div className={`grid2 ${styles.cards}`}>
        <section className={`card stack ${styles.notifications}`}>
          <h2>Notificações</h2>
          <BlockError what="as notificações" error={prefs.error} onRetry={prefs.reload} />
          {p ? <>
            {NOTIFICATION_OPTIONS.map(([key, label]) => <NotificationSwitch key={key} label={label} checked={p[key]} disabled={savingPrefs} busy={savingPrefs && savingPref === key}
              onChange={(checked) => void savePrefs(key, { [key]: checked })} />)}
            <fieldset className={styles.reminders}>
              <legend>Quando avisar antes da sua vez</legend>
              {[15, 10, 5, 1].map((minutes) => minutes === 5
                ? <span key={minutes} className={styles.always}>5 min · sempre ativo</span>
                : <NotificationSwitch key={minutes} label={`${minutes} min`} checked={p.reminder_minutes.includes(minutes)} disabled={savingPrefs} busy={savingPrefs && savingPref === `reminder:${minutes}`}
                  onChange={(checked) => void savePrefs(`reminder:${minutes}`, { reminder_minutes: checked ? [...p.reminder_minutes, minutes] : p.reminder_minutes.filter((value) => value !== minutes) })} />)}
            </fieldset>
            <p className="small muted" style={{ margin: 0 }}>O aviso de 5 minutos e o de “sua vez chegou” são sempre enviados.</p>
          </> : !prefs.error && <div role="status" aria-label="Carregando notificações"><Skeleton h={140} /></div>}
        </section>
        {mfaAllowed && <section id="mfa" className={`card stack ${styles.totp}`}>
          <h2>Autenticação em dois fatores</h2>
          <p className="muted small">
            {isStreamerOnlyMfa
              ? 'Protege sua conta Time de Fora e autoriza o cadastro e a alteração da sua chave Pix de streamer.'
              : 'Protege sua conta Time de Fora e autoriza o vínculo do PlayStation App. Este código não é o da Sony.'}
          </p>
          {returnToOwner && me.roles.includes('owner') && <SettingsMfaRecovery enabled={me.mfa_enabled} verified={me.mfa_verified} />}
          {returnToBanking && me.mfa_enabled && me.mfa_verified && (
            <div><Link className="btn primary" href={returnToBanking}>Voltar para Configurações de recebimento</Link></div>
          )}
          {me.mfa_enabled ? <>
            <div><span className="pill green">Ativa</span></div>
            {me.roles.includes('owner') && <Alert kind="warn" dismissible={false}>Ao desativar, você não poderá criar novos vínculos nem revogar vínculos do PlayStation App. Essas ações exigem autenticação em dois fatores ativa. Ative-a novamente para voltar a realizá-las.</Alert>}
            {isStreamerOnlyMfa && <Alert kind="warn" dismissible={false}>Ao desativar, você não poderá cadastrar nem alterar sua chave Pix de streamer até ativar a autenticação em dois fatores novamente.</Alert>}
            <DigitCodeField
              label="Código atual para desativar (6 dígitos)"
              length={6}
              autoComplete="one-time-code"
              value={code}
              onError={(message) => toast('error', message)}
              onChange={setCode}
            />
            <BusyButton className="btn danger" busy={isActing('mfa-disable')} busyLabel="Desativando…" disabled={code.length !== 6} onClick={() => void act('mfa-disable', () => run(async () => { await post('/me/mfa/disable', { code }); setCode(''); await refresh(); }, 'Autenticação em dois fatores desativada.'))}>Desativar</BusyButton>
          </> : !mfa ? <BusyButton className="btn primary" busy={isActing('mfa-setup')} busyLabel="Preparando…" onClick={() => void act('mfa-setup', () => run(async () => setMfa(await post('/me/mfa/setup')), 'Escaneie ou digite a chave no seu app autenticador.', 'info'))}>Ativar</BusyButton> : <>
            <div className="mfa-qr">
              <p className="small" style={{ margin: 0 }}>Escaneie o QR code com o aplicativo autenticador (Google Authenticator, Microsoft Authenticator, Authy…):</p>
              <QrCode value={mfa.otpauth_uri} label="QR code para configurar o aplicativo autenticador" />
              <p className="small" style={{ margin: 0 }}>Ou digite a chave manualmente:<br /><code style={{ wordBreak: 'break-all' }}>{mfa.secret}</code></p>
            </div>
            <DigitCodeField
              label="Código de 6 dígitos"
              length={6}
              autoComplete="one-time-code"
              value={code}
              onError={(message) => toast('error', message)}
              onChange={setCode}
              onSubmit={() => { if (code.length === 6) void confirmMfa(); }}
            />
            <BusyButton className="btn primary" busy={isActing('mfa-confirm')} busyLabel="Confirmando…" disabled={code.length !== 6} onClick={() => void confirmMfa()}>Confirmar</BusyButton>
          </>}
          {mfaError && <Alert kind="warn" dismissible={false}><span>{mfaError.message}{' '}
            {mfaError.code === 'recent_login_required' && <Link href="/entrar?proximo=/configuracoes">Entrar novamente</Link>}
            {mfaError.code === 'mfa_required' && <Link href="/mfa?proximo=/configuracoes">Confirmar segundo fator</Link>}
          </span></Alert>}
          {recovery.length > 0 && <Alert kind="warn" dismissible={false}><span>Códigos de recuperação (guarde agora, não serão exibidos de novo): <code>{recovery.join('  ')}</code></span></Alert>}
        </section>}
        <section className="card stack">
          <h2>Privacidade e dados (LGPD)</h2>
          <div className="row"><BusyButton className="btn" busy={isActing('export')} busyLabel="Preparando…" onClick={() => void exportData()}>Baixar meus dados</BusyButton><a className="btn" href="/privacidade">Política de privacidade</a></div>
          <div className={styles.request_form}>
            <Field label="O que você quer pedir" hint={DR_HELP[dr.request_type]}>
              <select value={dr.request_type} onChange={(e) => setDr({ ...dr, request_type: e.target.value })}>
                {Object.entries(DR_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
            </Field>
            {dr.request_type !== 'deletion' && <Field label="Detalhes (opcional)"><input maxLength={500} value={dr.details} onChange={(e) => setDr({ ...dr, details: e.target.value })} /></Field>}
            <BusyButton className="btn primary" busy={isActing('dsr')} busyLabel="Enviando…" onClick={() => void sendRequest()}>{dr.request_type === 'deletion' ? 'Ir para exclusão' : 'Enviar solicitação'}</BusyButton>
          </div>
          <BlockError what="os seus pedidos de privacidade" error={drs.error} onRetry={drs.reload} />
          {!!drs.data?.length && <LimitedScroll label="Solicitações de privacidade" limit={2}>
            {drs.data.map((d) => <div key={d.id} className={`small ${styles.request}`}>{DR_LABEL[d.request_type]} · {DATA_REQUEST_STATUS[d.status] || d.status} · {dateTime(d.created_at)} {d.resolution && `— ${d.resolution}`}</div>)}
          </LimitedScroll>}
        </section>
        <section className="card stack">
          <div className="spread"><h2>Sessões ativas</h2><BusyButton className="btn sm" busy={isActing('revoke-others')} busyLabel="Encerrando…" disabled={!sessions.data?.some((session) => !session.current)} onClick={() => void act('revoke-others', () => run(async () => { await post('/me/sessions/revoke-others'); await sessions.reload(); }, 'Outras sessões encerradas.'))}>Encerrar as outras</BusyButton></div>
          <BlockError what="as sessões ativas" error={sessions.error} onRetry={sessions.reload} />
          {sessions.data?.length ? <LimitedScroll label="Lista de sessões ativas">
            {sessions.data.map((session) => (
              <div key={session.id} className={styles.session}>
                <div title={session.user_agent || undefined}>
                  <p><b>{describeDevice(session.user_agent)}</b>{session.current && <span className="pill green">Esta sessão</span>}</p>
                  <p className="small muted">Último acesso em {dateTime(session.last_seen_at)} · IP {session.ip}</p>
                </div>
                {!session.current && <BusyButton className="btn sm danger" busy={isActing(`session:${session.id}`)} busyLabel="Encerrando…" onClick={() => void act(`session:${session.id}`, () => run(async () => { await del(`/me/sessions/${session.id}`); await sessions.reload(); }, 'Sessão encerrada.'))}>Encerrar</BusyButton>}
              </div>
            ))}
          </LimitedScroll> : !sessions.error && (sessions.data ? <Empty>Nenhuma sessão ativa.</Empty> : <Skeleton h={100} />)}
        </section>
      </div>
      {confirmation}
    </div>
  );
}
export default function Page() { return <RequireAuth><Config /></RequireAuth>; }

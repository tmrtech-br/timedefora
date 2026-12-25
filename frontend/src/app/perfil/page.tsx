'use client';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useRef, useState } from 'react';
import { Clock, Gamepad2, Heart, Wallet } from 'lucide-react';
import GoogleButton from '@/components/GoogleButton';
import PasswordForm from '@/components/PasswordForm';
import AccountDeletion from '@/components/AccountDeletion';
import RequireAuth from '@/components/RequireAuth';
import UserAvatar from '@/components/UserAvatar';
import { useConfirm } from '@/components/admin/common';
import { Alert, BlockError, Field, Modal, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, del, patch, post } from '@/lib/api';
import { avatarRemoveErrorMessage, avatarUploadErrorMessage, removeAvatarFile, uploadAvatarFile, validateAvatarFile } from '@/lib/avatar';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents } from '@/lib/format';
import styles from './profile.module.css';

type Stats = { minutes_played: number; sessions: number; total_spent_cents: number; favorites: number; top_games: { title: string; minutes: number }[] };
type Link_ = { id: string; provider: string; link_type: string; provider_email: string | null; public_url: string | null; display_name: string | null };

const playedTime = (minutes: number) => minutes < 60 ? `${minutes} min` : `${(minutes / 60).toLocaleString('pt-BR', { maximumFractionDigits: 1 })} h`;
const providerNames: Record<string, string> = { google: 'Google', twitch: 'Twitch', kick: 'Kick', discord: 'Discord' };

function Perfil() {
  const { me, refresh } = useAuth();
  const sp = useSearchParams();
  const stats = useApi<Stats>('/me/stats');
  const links = useApi<Link_[]>('/me/linked-accounts');
  const { isActing, act } = useActing();
  const [f, setF] = useState({ full_name: '', username: '' });
  const msgSeq = useRef(1);
  const [msg, setMsg] = useState<{ id: number; k: 'ok' | 'error'; t: string } | null>(sp.get('google') === 'vinculado' ? { id: 1, k: 'ok', t: 'Conta Google vinculada.' } : sp.get('google') === 'ja_vinculado' ? { id: 1, k: 'error', t: 'Esta conta Google já está vinculada a outro usuário.' } : null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [passwordOpen, setPasswordOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploadingAvatar, setUploadingAvatar] = useState(false);
  const [removingAvatar, setRemovingAvatar] = useState(false);
  const [sure, confirmation] = useConfirm();
  const avatarInput = useRef<HTMLInputElement>(null);
  const [profile, setProfile] = useState({ provider: 'twitch', public_url: '' });
  const showMsg = (k: 'ok' | 'error', t: string) => setMsg({ id: ++msgSeq.current, k, t });
  useEffect(() => { if (me) setF({ full_name: me.full_name, username: me.username }); }, [me]);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setMsg(null); setFields({});
    try { await fn(); showMsg('ok', ok); await refresh(); } catch (e) { const a = e as ApiError; showMsg('error', a.message); setFields(a.fields || {}); }
  };
  async function upload(file: File) {
    const validationError = validateAvatarFile(file);
    if (validationError) {
      setFields({});
      showMsg('error', validationError);
      return;
    }
    setMsg(null);
    setFields({});
    setUploadingAvatar(true);
    try {
      await uploadAvatarFile(file);
      showMsg('ok', 'Avatar atualizado.');
      await refresh();
    } catch (e) {
      showMsg('error', avatarUploadErrorMessage(e));
    } finally {
      setUploadingAvatar(false);
    }
  }
  async function removeAvatar() {
    if (uploadingAvatar || removingAvatar) return;
    setMsg(null);
    setFields({});
    setRemovingAvatar(true);
    try {
      await removeAvatarFile();
      showMsg('ok', 'Foto de perfil removida.');
      await refresh();
    } catch (e) {
      showMsg('error', avatarRemoveErrorMessage(e));
    } finally {
      setRemovingAvatar(false);
    }
  }
  async function removeLink(link: Link_) {
    const name = providerNames[link.provider] ?? link.provider;
    if (!await sure({ title: `Remover a conta ${name}?`, confirm: 'Remover', danger: true, compact: true,
      message: link.provider === 'google' ? 'Você deixará de entrar com esta conta Google.' : 'O link do perfil público sairá da sua conta.' })) return;
    await act(`link:${link.id}`, () => run(async () => { await del(`/me/linked-accounts/${link.id}`); links.reload(); }, 'Conta removida.'));
  }
  if (!me) return null;
  const changed = f.full_name.trim() !== me.full_name || f.username.trim() !== me.username;
  const passwordTitle = me.has_password ? 'Alterar senha' : 'Definir senha';
  return (
    <div className="stack">
      <PageHeader title="Perfil" subtitle="Seus dados, contas vinculadas e estatísticas." />
      {msg && <Alert key={msg.id} kind={msg.k}>{msg.t}</Alert>}
      <div className={styles.profileCards}>
        <section className={`card stack ${styles.compact} ${styles.personal}`}>
          <h2>Dados pessoais</h2>
          <div className={styles.avatarBox}>
            <button type="button" className={styles.avatarButton} aria-label="Trocar avatar" aria-busy={uploadingAvatar || removingAvatar || undefined} disabled={uploadingAvatar || removingAvatar} onClick={() => avatarInput.current?.click()}>
              <UserAvatar src={me.avatar_url} username={me.username} fullName={me.full_name} />
            </button>
            <button type="button" className={`btn sm ${styles.removeAvatar}`} disabled={uploadingAvatar || removingAvatar} onClick={() => avatarInput.current?.click()}>
              {uploadingAvatar ? 'Enviando…' : 'Trocar foto'}
            </button>
            {me.avatar_url && (
              <button type="button" className={`btn sm ${styles.removeAvatar}`} aria-busy={removingAvatar || undefined} disabled={uploadingAvatar || removingAvatar} onClick={() => void removeAvatar()}>
                {removingAvatar ? 'Removendo…' : 'Remover foto'}
              </button>
            )}
          </div>
          <input ref={avatarInput} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file && !uploadingAvatar && !removingAvatar) void upload(file);
          }} />
          <Field label="Nome completo (privado)" required error={fields.full_name}><input maxLength={120} value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} /></Field>
          <Field label="Nome de usuário público" required hint="Aparece nas filas. Use 3 a 24 letras, números, _ ou . sem palavrões ou discriminação." error={fields.username}><input maxLength={24} value={f.username} onChange={(e) => { setF({ ...f, username: e.target.value }); setFields((current) => ({ ...current, username: '' })); }} /></Field>
          <div className={`row ${styles.actions}`}>
            <BusyButton className="btn primary" busy={saving} busyLabel="Salvando…" disabled={!changed || saving} onClick={async () => {
              const miss: Record<string, string> = {};
              if (!f.full_name.trim()) miss.full_name = 'Preencha este campo.';
              if (!f.username.trim()) miss.username = 'Preencha este campo.';
              if (Object.keys(miss).length) { setFields(miss); showMsg('error', 'Preencha os campos obrigatórios.'); return; }
              setSaving(true);
              try { await run(() => patch('/me', { full_name: f.full_name.trim(), username: f.username.trim() }), 'Perfil atualizado.'); }
              finally { setSaving(false); }
            }}>Salvar</BusyButton>
            <button type="button" className="btn" onClick={() => setPasswordOpen(true)}>{passwordTitle}</button>
          </div>
          {!me.email_verified && <a className="link-purple small" href="/verificar-email">Confirmar e-mail da conta</a>}
        </section>
        <section className={`card stack ${styles.compact} ${styles.stats}`}>
          <h2>Estatísticas</h2>
          <BlockError what="as estatísticas" error={stats.error} onRetry={stats.reload} />
          {stats.data ? <dl className={styles.statList}>{([
              [Clock, 'Tempo jogado', playedTime(stats.data.minutes_played)],
              [Gamepad2, 'Sessões', stats.data.sessions],
              [Wallet, 'Total gasto', moneyWithCents(stats.data.total_spent_cents)],
              [Heart, 'Favoritos', stats.data.favorites],
            ] as const).map(([Icon, label, value]) => <div key={label}><dt><Icon size={16} aria-hidden /> {label}</dt><dd>{value}</dd></div>)}</dl>
          : !stats.error && <div role="status" aria-label="Carregando estatísticas"><Skeleton h={120} /></div>}
          {stats.data && <div className={styles.topGames}><span>Mais jogados</span>{stats.data.top_games.length ? <ul tabIndex={stats.data.top_games.length > 3 ? 0 : undefined} aria-label="Mais jogados">{stats.data.top_games.map((t, index) => <li key={`${t.title}-${index}`}><span title={t.title}>{t.title}</span><span>{t.minutes} min</span></li>)}</ul> : <span>—</span>}{stats.data.top_games.length > 3 && <span className={styles.topGamesHint}>Role para ver mais jogos</span>}</div>}
          <p className="small dim">Conta criada em {dateTime(me.created_at)}.</p>
        </section>
        <section className={`card stack ${styles.compact} ${styles.linked}`}>
          <h2>Contas vinculadas</h2>
          <BlockError what="as contas vinculadas" error={links.error} onRetry={links.reload} />
          {!links.data && !links.error && <div role="status" aria-label="Carregando contas vinculadas"><Skeleton h={72} /></div>}
          {links.data?.map((l) => {
            const provider = Object.hasOwn(providerNames, l.provider) ? providerNames[l.provider] : undefined;
            return (
              <div key={l.id} className="spread">
                <span className={styles.linkedAccount}>
                  {provider ? (
                    <span className={styles.providerMark} data-provider={l.provider}>
                      <img src={`/${l.provider}.svg`} alt={provider} width={18} height={18} />
                    </span>
                  ) : <b>{l.provider}</b>}
                  {l.public_url ? (
                    <a className="link-purple" href={l.public_url} target="_blank" rel="noopener noreferrer">{l.display_name || 'Abrir perfil'}</a>
                  ) : <span>{l.provider_email || l.display_name || 'Conta vinculada'}</span>}
                </span>
                <BusyButton className="btn sm danger" busy={isActing(`link:${l.id}`)} busyLabel="Removendo…" onClick={() => void removeLink(l)}>Remover</BusyButton>
              </div>
            );
          })}
          {!links.data?.some((l) => l.provider === 'google') && <GoogleButton intent="link" label="Vincular conta Google" />}
          <div className={styles.linkForm}>
            <Field label="Serviço">
              <select value={profile.provider} onChange={(e) => setProfile({ ...profile, provider: e.target.value })}>
                <option value="twitch">Twitch</option><option value="kick">Kick</option><option value="discord">Discord</option>
              </select>
            </Field>
            <Field label="URL do perfil público" error={fields.public_url}>
              <input type="url" placeholder="https://..." maxLength={500} value={profile.public_url}
                onChange={(e) => { setProfile({ ...profile, public_url: e.target.value }); setFields((current) => ({ ...current, public_url: '' })); }} />
            </Field>
            <BusyButton className="btn" busy={isActing('link-add')} busyLabel="Adicionando…" disabled={!profile.public_url.trim()}
              onClick={() => void act('link-add', () => run(async () => { await post('/me/linked-accounts', { ...profile, public_url: profile.public_url.trim() }); setProfile({ ...profile, public_url: '' }); links.reload(); }, 'Perfil público adicionado.'))}>Adicionar</BusyButton>
          </div>
          <p className="small dim">Só o link do seu perfil público. Não pedimos login nem senha desses serviços.</p>
        </section>
        <div className={styles.deletion}><AccountDeletion onDefinePassword={() => setPasswordOpen(true)} /></div>
      </div>
      {passwordOpen && <Modal title={passwordTitle} onClose={() => setPasswordOpen(false)} allowEscape compact>
        <PasswordForm hasPassword={me.has_password} onChanged={refresh} className={styles.form} />
      </Modal>}
      {confirmation}
    </div>
  );
}
export default function Page() { return <RequireAuth><Suspense><Perfil /></Suspense></RequireAuth>; }

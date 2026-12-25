'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { FileText, Info, LockKeyhole, Settings2, UserRound } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import GoogleButton from '@/components/GoogleButton';
import { PasswordConfirmation, PasswordField, PasswordRequirements, passwordMeetsRequirements } from '@/components/PasswordFields';
import { Alert, Field } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { safeNextPath, useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import styles from './register.module.css';
import settingsStyles from '../configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';

export default function Cadastro() {
  const router = useRouter();
  const { refresh } = useAuth();
  const features = useFeatures();
  const [f, setF] = useState({ full_name: '', username: '', email: '', password: '', password_confirm: '', accept_terms: false, accept_privacy: false, confirm_adult: false, marketing_opt_in: false, owner_interest: false });
  useEffect(() => { if (new URLSearchParams(window.location.search).has('alugar')) setF((c) => ({ ...c, owner_interest: true })); }, []);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const requirementsId = useId();
  const confirmationId = useId();
  const meetsRequirements = passwordMeetsRequirements(f.password);
  const mismatch = Boolean(f.password_confirm) && f.password !== f.password_confirm;
  // Quem veio de um jogo volta para ele depois de confirmar o e-mail ou de entrar.
  const [next, setNext] = useState('');
  useEffect(() => {
    const target = new URLSearchParams(window.location.search).get('proximo');
    if (target) setNext(`?proximo=${encodeURIComponent(safeNextPath(target))}`);
  }, []);
  const set = (k: keyof typeof f, v: string | boolean) => setF((current) => ({ ...current, [k]: v }));
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || features?.signup_enabled === false || !meetsRequirements) return;
    setError('');
    if (f.password !== f.password_confirm) return;
    setErrors({});
    if (!f.accept_terms || !f.accept_privacy || !f.confirm_adult) {
      setError('Aceite os termos de uso, a política de privacidade e confirme ter 18 anos ou mais para continuar.');
      return;
    }
    setBusy(true);
    try {
      await post('/auth/register', f);
      await refresh();
      router.push(`/verificar-email${next}`);
    } catch (err) {
      if (err instanceof ApiError) { setError(err.message); setErrors(err.fields); } else setError('Erro ao cadastrar.');
    } finally { setBusy(false); }
  }
  return (
    <AuthCard wide title="Criar conta" subtitle="Crie sua conta no Time de Fora para entrar nas filas, jogar e muito mais.">
      {features?.signup_enabled === false && <Alert kind="warn">Novos cadastros estão desativados no momento. Tente novamente mais tarde.</Alert>}
      {error && <Alert kind="error">{error}</Alert>}
      <form id="signup-form" className={styles.form} onSubmit={submit} noValidate>
        <div className={styles.top}>
          <section className={styles.section} aria-labelledby="cad-dados">
            <header className={styles.head}>
              <span className={styles.icon} aria-hidden><UserRound size={20} /></span>
              <div><h2 id="cad-dados">Dados pessoais</h2><p>Informações básicas da sua conta.</p></div>
            </header>
            <div className={styles.fields}>
              <Field label="Nome completo" required error={errors.full_name}><input maxLength={120} autoComplete="name" value={f.full_name} onChange={(e) => set('full_name', e.target.value)} required /></Field>
              <div>
                <Field label="Nome de usuário público" required error={errors.username} hint="3 a 24 caracteres: letras, números, _ ou ."><input maxLength={24} autoComplete="username" value={f.username} onChange={(e) => set('username', e.target.value)} required /></Field>
                <p className={styles.notice}><Info size={14} aria-hidden /><span>Apenas o nome de usuário público é exibido nas filas públicas.</span></p>
              </div>
              <Field label="E-mail" required error={errors.email}><input maxLength={254} type="email" autoComplete="email" value={f.email} onChange={(e) => set('email', e.target.value)} required /></Field>
            </div>
          </section>
          <section className={`${styles.section} ${styles.divided}`} aria-labelledby="cad-seguranca">
            <header className={styles.head}>
              <span className={styles.icon} aria-hidden><LockKeyhole size={20} /></span>
              <div><h2 id="cad-seguranca">Segurança da conta</h2><p>Defina uma senha forte para proteger sua conta.</p></div>
            </header>
            <div className={styles.fields}>
              <PasswordField label="Senha" value={f.password} onChange={(value) => set('password', value)}
                describedBy={requirementsId} error={errors.password} />
              <div>
                <PasswordField label="Confirmar senha" value={f.password_confirm} onChange={(value) => set('password_confirm', value)}
                  describedBy={confirmationId} invalid={mismatch} error={errors.password_confirm} />
                <PasswordConfirmation id={confirmationId} value={f.password_confirm} mismatch={mismatch} />
              </div>
              <PasswordRequirements password={f.password} id={requirementsId} />
            </div>
          </section>
        </div>
        <hr className={styles.rule} />
        <div className={styles.prefs}>
          <section className={styles.section} aria-labelledby="cad-termos">
            <header className={`${styles.head} ${styles.headSmall}`}>
              <span className={styles.icon} aria-hidden><FileText size={20} /></span>
              <h2 id="cad-termos">Termos obrigatórios</h2>
            </header>
            <div className={styles.consents}>
              <label className={settingsStyles.switchRow}><span>Declaro ter <b>18 anos ou mais</b> (a contratação é exclusiva para maiores de 18 anos).</span><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={f.confirm_adult} onChange={(e) => set('confirm_adult', e.target.checked)} /></label>
              <label className={settingsStyles.switchRow}><span>Li e aceito os <Link className="link-purple" href="/termos" target="_blank" rel="noopener noreferrer">termos de uso</Link> e a <Link className="link-purple" href="/politica-cancelamento" target="_blank" rel="noopener noreferrer">política de cancelamento e reembolso</Link>.</span><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={f.accept_terms} onChange={(e) => set('accept_terms', e.target.checked)} /></label>
              <label className={settingsStyles.switchRow}><span>Li e aceito a <Link className="link-purple" href="/privacidade" target="_blank" rel="noopener noreferrer">política de privacidade</Link>.</span><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={f.accept_privacy} onChange={(e) => set('accept_privacy', e.target.checked)} /></label>
            </div>
          </section>
          <section className={`${styles.section} ${styles.divided}`} aria-labelledby="cad-opcionais">
            <header className={`${styles.head} ${styles.headSmall}`}>
              <span className={styles.icon} aria-hidden><Settings2 size={20} /></span>
              <h2 id="cad-opcionais">Preferências opcionais</h2>
            </header>
            <div className={styles.consents}>
              <label className={settingsStyles.switchRow}><span>Tenho interesse em <b>alugar o meu console</b> e ganhar dinheiro com ele (opcional). <Link className="link-purple" href="/alugue-seu-console" target="_blank" rel="noopener noreferrer">Saiba como</Link></span><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={f.owner_interest} onChange={(e) => set('owner_interest', e.target.checked)} /></label>
              <label className={settingsStyles.switchRow}><span>Quero receber novidades e promoções por e-mail. Posso cancelar a qualquer momento (opcional).</span><input className={`switch ${settingsStyles.toggle}`} type="checkbox" role="switch" checked={f.marketing_opt_in} onChange={(e) => set('marketing_opt_in', e.target.checked)} /></label>
            </div>
          </section>
        </div>
        <div className={styles.actions}>
          <BusyButton type="submit" className="btn primary block" busy={busy} busyLabel="Criando conta…" disabled={busy || !meetsRequirements || !f.confirm_adult || !f.accept_terms || !f.accept_privacy || f.password !== f.password_confirm || features?.signup_enabled === false}>Cadastrar</BusyButton>
          {features?.signup_enabled !== false && <GoogleButton label="Cadastrar com Google" />}
          <p className="small muted" style={{ textAlign: 'center', margin: 0 }}>Já tem conta? <Link className="link-purple" href={`/entrar${next}`}>Entrar</Link></p>
        </div>
      </form>
    </AuthCard>
  );
}

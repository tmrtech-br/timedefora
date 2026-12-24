'use client';

import Link from 'next/link';
import { useEffect, useState, useRef } from 'react';
import { BarChart3, CircleHelp, Headphones, Landmark, LifeBuoy, MonitorSmartphone } from 'lucide-react';
import { Alert, Field } from '@/components/ui';
import { ApiError, post, put } from '@/lib/api';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { DataTable, DropdownActions, useAction } from '@/components/admin/common';
import OwnerDashboard from '@/components/owner/OwnerDashboard';
import OwnerConsoles from '@/components/owner/OwnerConsoles';
import OwnerHelp from '@/components/owner/OwnerHelp';
import SupportPanel from '@/components/SupportPanel';
import type { OwnerConsole, PsnAccount } from '@/components/owner/shared';
import { BusyButton } from '@/components/busy/Busy';

type Destination = { kind: 'pix' | 'bank'; masked: string; updated_at: string };
type Payout = { id: string; amount_cents: number; status: string; destination_masked: string | null; paid_at: string | null; proof_url: string | null; owner_share_bps?: number; base_cents?: number; game: string };
const PAYOUT_LABEL: Record<string, string> = { scheduled: 'Agendado', waiting_destination: 'Cadastre sua chave Pix', awaiting_manual: 'Em pagamento',
  processing: 'Enviando', paid: 'Pago', failed: 'Em análise pela equipe', cancelled: 'Cancelado' };

const MENU = [
  { id: 'dashboard', label: 'Resumo', icon: BarChart3 },
  { id: 'cadastro', label: 'Cadastro', icon: MonitorSmartphone },
  { id: 'recebimento', label: 'Configurações bancárias', icon: Landmark },
  { id: 'suporte', label: 'Suporte', icon: Headphones },
  { id: 'ajuda', label: 'Ajuda', icon: CircleHelp },
] as const;
type Tab = typeof MENU[number]['id'];

/** Visão da equipe sobre o portal de outra pessoa: consultar pode, alterar ou enviar não. */
const ReadOnlyNotice = () => <Alert inline kind="info">Visualização: somente o proprietário altera.</Alert>;

/** Portal do proprietário: um menu por assunto (o console escolhido é compartilhado entre os menus). */
export default function OwnerInventory({ readOnly = false }: { readOnly?: boolean }) {
  const consoles = useApi<OwnerConsole[]>('/owner/consoles');
  const accounts = useApi<PsnAccount[]>('/owner/psn-accounts', 8000);   // a equipe pode desativar a conta
  const [tab, setTab] = useState<Tab>('dashboard');
  const [supportOpen, setSupportOpen] = useState(false);
  const { me } = useAuth();
  const openSupport = () => setSupportOpen(true);
  const hasSubmitted = !!consoles.data?.some((c) => c.review_status === 'submitted');
  const reloadConsoles = consoles.reload;
  useEffect(() => {
    if (!hasSubmitted) return;
    const refresh = () => {
      if (document.visibilityState === 'visible') void reloadConsoles();
    };
    const timer = setInterval(refresh, 15000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [hasSubmitted, reloadConsoles]);
  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.slice(1);
      if (['psn', 'jogos', 'disponibilidade', 'roteiros'].includes(h)) {
        window.history.replaceState(null, '', '#cadastro');
        setTab('cadastro');
      } else setTab(MENU.find((item) => item.id === h)?.id ?? 'dashboard');
    };
    fromHash();
    window.addEventListener('hashchange', fromHash);
    return () => window.removeEventListener('hashchange', fromHash);
  }, []);
  const go = (id: Tab) => { setTab(id); try { window.history.replaceState(null, '', `#${id}`); } catch { /* */ } };
  const title = MENU.find((m) => m.id === tab)?.label;
  // Card 503 (O11): no celular as abas ficam numa linha só; a aberta aparece sem precisar rolar.
  const menu = useRef<HTMLElement>(null);
  useEffect(() => {
    const box = menu.current, on = box?.querySelector('[aria-current]');
    if (box && on) box.scrollLeft += on.getBoundingClientRect().left - box.getBoundingClientRect().left - (box.clientWidth - on.clientWidth) / 2;
  }, [tab]);

  return <div className="admin-grid owner-portal">
    <nav ref={menu} className="admin-nav" aria-label="Menu do proprietário">
      {MENU.map((m) => <a key={m.id} href={`#${m.id}`} className={tab === m.id ? 'on' : ''} aria-current={tab === m.id ? 'page' : undefined}
        onClick={(e) => { e.preventDefault(); go(m.id); }}><m.icon size={16} aria-hidden />{m.label}</a>)}
    </nav>
    <div className="stack">
      {tab !== 'dashboard' && <h2 className="owner-title">{title}</h2>}
      {consoles.error && <Alert inline kind="error">{consoles.error.message}</Alert>}
      {readOnly && ['cadastro', 'recebimento', 'suporte'].includes(tab) && <ReadOnlyNotice />}
      {tab === 'dashboard' && <OwnerDashboard />}
      {tab === 'cadastro' && me && <OwnerConsoles key={me.id} ownerId={me.id} consoles={consoles.data} accounts={accounts.data}
        reload={consoles.reload} reloadAccounts={accounts.reload} onSupport={openSupport} readOnly={readOnly} />}
      {tab === 'recebimento' && <Payments readOnly={readOnly} />}
      {tab === 'suporte' && <Support onSupport={openSupport} readOnly={readOnly} />}
      {tab === 'ajuda' && <OwnerHelp onSupport={readOnly ? undefined : openSupport} />}
    </div>
    {!readOnly && <SupportPanel open={supportOpen} onClose={() => setSupportOpen(false)} />}
  </div>;
}

function Payments({ readOnly = false }: { readOnly?: boolean } = {}) {
  const destination = useApi<Destination>('/owner/payout-destination');
  const payouts = useApi<Payout[]>('/owner/payouts', 60000);
  const features = useFeatures();
  const sla = features?.owner_payout_sla_text || 'em até 2 dias úteis após o encerramento da sessão, por transferência Pix manual da equipe';
  const formatShare = (bps?: number) => bps == null ? '—' : `${(bps / 100).toLocaleString('pt-BR')}%`;
  return <section className="stack" id="recebimento">
    <div className="card stack">
      <h2 style={{ margin: 0 }}>Onde receber</h2>
      <ul className="small muted owner-payout-rules" aria-label="Regra de repasse">
        <li><b>Quando:</b> o repasse é realizado {sla}.</li>
        <li><b>Como:</b> apenas por Pix. Sua parte de cada sessão é apurada conforme o percentual vigente registrado na data da venda.</li>
        <li><b>O que trava:</b> só conta sessão concluída sem problemas. Sem chave Pix cadastrada em seu nome, os valores permanecem identificados e disponíveis para regularização, e o console não pode ser publicado (a chave é obrigatória).</li>
      </ul>
      {destination.data?.kind === 'pix' && (
        <Alert inline kind="ok">Atual: Pix · {destination.data.masked} (desde {dateTime(destination.data.updated_at)})</Alert>
      )}
      {destination.data?.kind === 'bank' && (
        <Alert inline kind="warn">
          <b>Cadastre sua chave Pix.</b> Sua conta bancária anterior ({destination.data.masked}, desde {dateTime(destination.data.updated_at)}) foi mantida apenas para regularização, mas os repasses agora são feitos somente por Pix e publicar um console exige uma chave Pix cadastrada.
        </Alert>
      )}
      {!destination.loading && !destination.error && !destination.data && (
        <Alert inline kind="warn">
          <b>Nenhuma chave Pix cadastrada.</b> Cadastre sua chave Pix abaixo para receber repasses e liberar a publicação do seu console.
        </Alert>
      )}
      <fieldset disabled={readOnly} className="owner-readonly-fieldset">
        <PayoutForm onSaved={destination.reload} />
      </fieldset>
    </div>
    <div className="card stack"><h2 style={{ margin: 0 }}>Meus repasses</h2>
      <DataTable limit={10} rows={payouts.data} error={payouts.error?.message} empty="Nenhum repasse ainda."
        cols={[['Valor', (r) => money(r.amount_cents)], ['Percentual', (r) => formatShare(r.owner_share_bps)], ['Sessão', (r) => r.game], ['Destino', (r) => r.destination_masked ?? '—'],
          ['Situação', (r) => PAYOUT_LABEL[r.status] ?? r.status], ['Pago em', (r) => (r.paid_at ? dateTime(r.paid_at) : '—')],
          ['', (r) => (r.proof_url ? <DropdownActions label={`Ações do repasse de ${r.game}`} actions={[{ id: 'proof', label: 'Comprovante', href: r.proof_url, target: '_blank', rel: 'noopener noreferrer' }]} /> : null)]]} /></div>
  </section>;
}

const PAYOUT_ERRORS: Record<string, string> = {
  invalid_password: 'Confirme sua senha atual para alterar o destino do repasse.',
  invalid_confirmation: 'Código inválido, expirado ou já utilizado. Solicite um novo código por e-mail.',
  rate_limited: 'Limite de tentativas atingido. Aguarde 15 minutos antes de tentar novamente.',
  invalid_pix_key: 'Informe uma chave PIX válida (CPF, CNPJ, e-mail, telefone ou chave aleatória).',
  pix_only: 'Os repasses são feitos apenas por Pix. Cadastre uma chave Pix.',
};

const PIX_TYPES = {
  cpf: { label: 'CPF', placeholder: '000.000.000-00', mode: 'numeric', pattern: '\\d{3}\\.?\\d{3}\\.?\\d{3}-?\\d{2}', title: 'Informe os 11 números do CPF.' },
  cnpj: { label: 'CNPJ', placeholder: '00.000.000/0000-00', mode: 'numeric', pattern: '\\d{2}\\.?\\d{3}\\.?\\d{3}/?\\d{4}-?\\d{2}', title: 'Informe os 14 números do CNPJ.' },
  email: { label: 'E-mail', placeholder: 'nome@exemplo.com', mode: 'email', pattern: '[^@\\s]+@[^@\\s]+\\.[^@\\s]+', title: 'Informe um e-mail completo.' },
  phone: { label: 'Telefone', placeholder: '(11) 91234-5678', mode: 'tel', pattern: '(\\+55)?[\\d\\s\\(\\)\\-]{10,18}', title: 'Informe o DDD e o número.' },
  random: { label: 'Chave aleatória', placeholder: '00000000-0000-0000-0000-000000000000', mode: 'text', pattern: '[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', title: 'Cole a chave aleatória completa, com os hífens.' },
} as const;
type PixType = keyof typeof PIX_TYPES;
/** A API reconhece telefone só no formato +55; os outros tipos seguem como digitados. */
function pixKeyValue(type: PixType, raw: string) {
  const key = raw.trim();
  return type === 'phone' && !key.startsWith('+') ? `+55${key.replace(/\D/g, '')}` : key;
}

function PayoutForm({ onSaved }: { onSaved: () => void }) {
  const { me } = useAuth();
  const [pixType, setPixType] = useState<PixType>('cpf');
  const { busy, msg, run } = useAction();
  const showPassword = me ? me.has_password : true;
  const identityField = showPassword ? (
    <Field label="Senha atual">
      <input name="current_password" type="password" autoComplete="current-password" maxLength={128} required={!!me?.has_password} />
    </Field>
  ) : <div className="stack">
    <Field label="Código de confirmação por e-mail">
      <input name="confirmation_code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{8}" minLength={8} maxLength={8} aria-describedby="payout-confirmation-help" required />
    </Field>
    <p id="payout-confirmation-help" className="small muted" style={{ margin: 0 }}>Confirme sua identidade com o código enviado ao seu e-mail. Ele expira em 5 minutos e só pode ser usado uma vez. Se atingir o limite de tentativas, aguarde 15 minutos.</p>
    <div><BusyButton shared busy={busy} busyLabel="Enviando…" className="btn" type="button" disabled={busy} onClick={() => {
      void run(() => post('/owner/payout-destination/confirmation'), 'Código enviado ao seu e-mail. Confira também a pasta de spam.');
    }}>Enviar novo código por e-mail</BusyButton></div>
  </div>;
  return <form className="stack" onSubmit={(event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form)) as Record<string, string>;
    values.pix_key = pixKeyValue(pixType, values.pix_key);
    values.pix_key_type = pixType === 'random' ? 'evp' : pixType;
    void run(async () => {
      try {
        await put('/owner/payout-destination', { kind: 'pix', ...values });
      } catch (err) {
        if (err instanceof ApiError && PAYOUT_ERRORS[err.code]) {
          throw new Error(PAYOUT_ERRORS[err.code]);
        }
        throw err;
      }
      form.reset();
      onSaved();
    }, 'Chave Pix salva.');
  }}>
    {msg}
    <div className="payout-grid owner-payout-fields">
      <Field label="Tipo de chave Pix"><select value={pixType} onChange={(e) => setPixType(e.target.value as PixType)}>
        {Object.entries(PIX_TYPES).map(([id, t]) => <option key={id} value={id}>{t.label}</option>)}</select></Field>
      <Field label="Chave Pix"><input key={pixType} name="pix_key" required minLength={5} maxLength={140} autoComplete="off"
        inputMode={PIX_TYPES[pixType].mode} placeholder={PIX_TYPES[pixType].placeholder} pattern={PIX_TYPES[pixType].pattern} title={PIX_TYPES[pixType].title} /></Field>
      {showPassword && identityField}
    </div>
    {!showPassword && identityField}
    <p className="small muted" style={{ margin: 0 }}>Você receberá um aviso por e-mail quando a chave Pix for alterada.</p>
    <div><BusyButton shared busy={busy} busyLabel="Salvando…" type="submit" className="btn primary" disabled={busy}>Salvar chave Pix</BusyButton></div>
  </form>;
}

function Support({ onSupport, readOnly }: { onSupport: () => void; readOnly: boolean }) {
  return <section className="stack" id="suporte">
    <div className="card stack">
      <h2 style={{ margin: 0 }}>Falar com a equipe</h2>
      <p className="muted" style={{ margin: 0 }}>Abra um chamado e acompanhe as respostas pelo site e por e-mail. Informe o nome do console no assunto para agilizar.</p>
      <div className="row">
        <button className="btn primary" onClick={onSupport} disabled={readOnly}><LifeBuoy size={16} aria-hidden />Falar com o suporte</button>
        {/* "Meus chamados" é de quem está logado, não do proprietário visualizado. */}
        {!readOnly && <Link className="btn" href="/suporte">Meus chamados</Link>}
      </div>
    </div>
    <div className="card how-rules"><h2>Antes de abrir um chamado</h2>
      <ul>
        <li><CircleHelp size={18} aria-hidden /><span>Veja o passo a passo em <a className="link-purple" href="#ajuda">Ajuda</a>.</span></li>
        <li><MonitorSmartphone size={18} aria-hidden /><span>Cadastro recusado? Leia as observações da equipe em Cadastro de console, ajuste e envie de novo.</span></li>
        <li><Landmark size={18} aria-hidden /><span>Repasse atrasado? Confira se sua chave Pix está cadastrada em Configurações bancárias.</span></li>
      </ul></div>
  </section>;
}

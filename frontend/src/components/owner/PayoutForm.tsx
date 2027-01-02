'use client';
import { useEffect, useState } from 'react';
import { Field } from '@/components/ui';
import { ApiError, post, put } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useAction } from '@/components/admin/common';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

/** Cadastro da chave Pix do proprietário; usado em "Onde receber" e na janela do cadastro do console. */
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

export function PayoutForm({ onSaved, onBusy, onError, onCancel, actionsClassName, suppressSuccessNotice = false }: {
  onSaved: () => void;
  onError?: () => void;
  onBusy?: (busy: boolean) => void;
  onCancel?: () => void;
  actionsClassName?: string;
  suppressSuccessNotice?: boolean;
}) {
  const { me } = useAuth();
  const [pixType, setPixType] = useState<PixType>('cpf');
  const { busy, msg, run } = useAction();
  const { isActing, act } = useActing();
  const saving = isActing('save');
  const sendingCode = isActing('code');
  const working = busy || saving || sendingCode;
  useEffect(() => onBusy?.(working), [working, onBusy]);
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
    <div><BusyButton busy={sendingCode} busyLabel="Enviando…" className="btn" type="button" disabled={working} onClick={() => {
      void act('code', () => run(() => post('/owner/payout-destination/confirmation'), 'Código enviado ao seu e-mail. Confira também a pasta de spam.'));
    }}>Enviar novo código por e-mail</BusyButton></div>
  </div>;
  return <form className="stack" onSubmit={(event) => {
    event.preventDefault();
    event.stopPropagation?.();   // dentro de uma janela, o envio não pode chegar ao formulário de baixo
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form)) as Record<string, string>;
    values.pix_key = pixKeyValue(pixType, values.pix_key);
    values.pix_key_type = pixType === 'random' ? 'evp' : pixType;
    void act('save', () => run(async () => {
      try {
        await put('/owner/payout-destination', { kind: 'pix', ...values });
      } catch (err) {
        onError?.();
        if (err instanceof ApiError && PAYOUT_ERRORS[err.code]) {
          throw new Error(PAYOUT_ERRORS[err.code]);
        }
        throw err;
      }
      form.reset();
      onSaved();
    }, suppressSuccessNotice ? undefined : 'Chave Pix salva.'));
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
    <div className={actionsClassName ?? (onCancel ? 'row' : undefined)}>
      <BusyButton busy={saving} busyLabel="Salvando…" type="submit" className="btn primary" disabled={working}>Salvar chave Pix</BusyButton>
      {onCancel && <button type="button" className="btn" disabled={working} onClick={onCancel}>Cancelar</button>}
    </div>
  </form>;
}

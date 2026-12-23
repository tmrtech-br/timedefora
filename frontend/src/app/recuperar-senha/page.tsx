'use client';
import Link from 'next/link';
import { useState } from 'react';
import AuthCard from '@/components/AuthCard';
import StatusPanel from '@/components/StatusPanel';
import { Alert, Field } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { BusyButton } from '@/components/busy/Busy';

export default function Recuperar() {
  const [email, setEmail] = useState('');
  const [msg, setMsg] = useState<{ k: 'ok' | 'error'; t: string } | null>(null);
  const [sending, setSending] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setMsg(null);
    setSending(true);
    try { const r = await post<{ message: string }>('/auth/password/forgot', { email }); setMsg({ k: 'ok', t: r.message }); }
    catch (err) { setMsg({ k: 'error', t: err instanceof ApiError ? err.message : 'Erro.' }); }
    finally { setSending(false); }
  }
  return (
    <AuthCard title="Recuperar senha" subtitle="Enviaremos um link válido por 30 minutos.">
      {msg?.k === 'ok' && <StatusPanel kind="ok" title="Pedido enviado"><p>{msg.t}</p></StatusPanel>}
      {msg?.k === 'error' && <Alert kind="error">{msg.t}</Alert>}
      <form className="stack" onSubmit={submit}>
        <Field label="E-mail da conta"><input maxLength={254} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></Field>
        <BusyButton type="submit" className="btn primary block" busy={sending} busyLabel="Enviando…" disabled={!email || sending}>Enviar instruções</BusyButton>
      </form>
      <Link className="btn block" href="/entrar">Voltar para entrar</Link>
    </AuthCard>
  );
}

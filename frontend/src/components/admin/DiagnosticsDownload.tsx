'use client';

import { useState } from 'react';
import { post, safeErrorMessage } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Field } from '../ui';

const PERIODS = [[1, 'Última hora'], [6, 'Últimas 6 horas'], [24, 'Últimas 24 horas'], [72, 'Últimos 3 dias']] as const;

/** Card 574: só superadmin. O servidor também barra: esconder aqui não é a proteção. */
export default function DiagnosticsDownload() {
  const { me } = useAuth();
  return me?.roles.includes('superadmin') ? <Download /> : null;
}

function Download() {
  const [hours, setHours] = useState(24);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function download() {
    setBusy(true);
    setError('');
    try {
      const file = await post<{ filename: string; content: string }>(`/admin/diagnostics/download?hours=${hours}`);
      const url = URL.createObjectURL(new Blob([file.content], { type: 'text/plain;charset=utf-8' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = file.filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(safeErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return <section className="card stack">
    <div>
      <h2>Diagnóstico</h2>
      <p className="muted">Baixa os registros recentes da API e do agente, com senhas, chaves e dados pessoais mascarados. Cada download fica na auditoria.</p>
    </div>
    <Field label="Período">
      <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
        {PERIODS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </Field>
    {error && <Alert inline kind="error">{error}</Alert>}
    <div><BusyButton className="btn primary" busy={busy} busyLabel="Gerando…" onClick={() => void download()}>Baixar diagnóstico</BusyButton></div>
  </section>;
}

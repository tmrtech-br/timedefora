'use client';
import { useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Field, Modal } from '@/components/ui';
import { get } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useAction } from './common';

type ConsoleOption = { id: string; code: string; name: string };
type ConsoleCheck = {
  console_code: string;
  console_name: string;
  blocked: boolean;
  subcode: string | null;
  reasons?: string[];
  reason_labels?: string[];
  detail: string;
};

export default function ConsoleCheckModal({ title, path, hint, onClose }: {
  title: string; path: string; hint: string; onClose: () => void;
}) {
  const consoles = useApi<ConsoleOption[]>('/admin/consoles');
  const [consoleId, setConsoleId] = useState('');
  const [result, setResult] = useState<ConsoleCheck | null>(null);
  const { run, msg, busy } = useAction();
  const forbiddenConsoles = consoles.error?.status === 403;
  const selectDisabled = busy || consoles.loading || Boolean(consoles.error);
  const placeholder = consoles.loading
    ? 'Carregando consoles…'
    : consoles.error
      ? 'Lista de consoles indisponível'
      : !(consoles.data?.length)
        ? 'Nenhum console disponível'
        : 'Selecione um console';
  const check = () => run(async () => {
    if (!consoleId) return;
    setResult(await get<ConsoleCheck>(`${path}?console_id=${encodeURIComponent(consoleId)}`));
  });
  return <Modal compact title={title} onClose={onClose}><div className="stack">
    {msg}
    {forbiddenConsoles
      ? <Alert inline kind="error">Sem permissão para listar consoles (menu Consoles). Peça acesso ou valide com um administrador.</Alert>
      : consoles.error && <Alert inline kind="error">{consoles.error.message}</Alert>}
    <Field label="Console" hint={hint}>
      <select disabled={selectDisabled} value={consoleId} onChange={(e) => { setConsoleId(e.target.value); setResult(null); }}>
        <option value="">{placeholder}</option>
        {(consoles.data ?? []).map((item) => <option key={item.id} value={item.id}>{item.code} · {item.name}</option>)}
      </select>
    </Field>
    <BusyButton className="btn primary" busy={busy} busyLabel="Testando…" disabled={selectDisabled || !consoleId} onClick={check}>Testar</BusyButton>
    {result && <Alert inline kind={result.blocked ? 'warn' : 'ok'}>
      <strong>{result.console_code} ({result.console_name}):</strong> {result.detail}
    </Alert>}
  </div></Modal>;
}

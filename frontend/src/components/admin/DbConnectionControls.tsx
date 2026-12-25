'use client';

import { useState } from 'react';
import { api, ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { BusyButton } from '@/components/busy/Busy';
import { useApi } from '@/lib/hooks';
import { Alert } from '../ui';
import { useConfirm } from './common';
import styles from './MaintenanceControls.module.css';

type Pool = { nome: string; tamanho: number | null; livres: number | null; esperando: number | null; maximo: number };
type Status = {
  limite_pooler: number;
  em_uso: number;
  maximo_desta_api: number;
  por_estado: { estado: string; sessoes: number; mais_antiga_s: number }[];
  ociosas_antigas: number;
  pools: Pool[];
  diagnostico: string[];
  minutos_padrao: number;
};

const age = (s: number) => (s >= 60 ? `${Math.floor(s / 60)} min` : `${s} s`);

export default function DbConnectionControls() {
  const { me } = useAuth();
  return me?.roles.includes('superadmin') ? <Controls /> : null;
}

function Controls() {
  const { data, error: loadError, reload } = useApi<Status>('/admin/db/connections', 10000);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState('');
  const [error, setError] = useState('');
  const [confirm, dialog] = useConfirm();
  const full = !!data && data.em_uso >= data.limite_pooler - 1;

  async function release() {
    const minutes = data?.minutos_padrao ?? 10;
    if (!await confirm({
      title: 'Liberar conexões do banco',
      confirm: 'Liberar',
      compact: true,
      message: `Encerra as conexões do banco ociosas há ${minutes} min ou mais (inclusive transações esquecidas). `
        + 'Não derruba sessões de jogo; a API reabre as conexões que precisar.',
    })) return;
    setBusy(true);
    setError('');
    setResult('');
    try {
      const r = await api<{ encerradas: number; minutos: number }>('/admin/db/connections/release', { method: 'POST', json: { minutes } });
      setResult(`${r.encerradas} conexão(ões) encerrada(s).`);
      reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Não foi possível liberar as conexões.');
    } finally {
      setBusy(false);
    }
  }

  return <section className={`card stack ${styles.card}`}>
    <div className={styles.header}>
      <div className={styles.summary}>
        <h2 className={styles.title}>Conexões do banco</h2>
        <p className={styles.statusRow}>
          <span className={`pill ${full ? 'red' : ''}`}>{data ? `${data.em_uso} de ${data.limite_pooler} em uso` : loadError ? 'Indisponível' : 'Consultando…'}</span>
          {data && data.ociosas_antigas > 0 && <span>{data.ociosas_antigas} ociosa(s) há mais de 2 min</span>}
        </p>
      </div>
      <div className={styles.actions}>
        <button type="button" className="btn sm" disabled={busy} onClick={reload}>Atualizar</button>
        <BusyButton className="btn sm danger" busy={busy} busyLabel="Liberando…" disabled={busy || !data} onClick={release}>Liberar conexões ociosas</BusyButton>
      </div>
    </div>
    {data && <ul className={styles.statusRow} style={{ flexDirection: 'column', alignItems: 'flex-start', paddingLeft: 18 }}>
      {data.diagnostico.map((line) => <li key={line}>{line}</li>)}
    </ul>}
    {data && <p className={styles.statusRow}>
      {data.por_estado.map((s) => <span key={s.estado}>{s.estado}: {s.sessoes} (mais antiga {age(s.mais_antiga_s)})</span>)}
      {data.pools.map((p) => <span key={p.nome}>pool {p.nome}: {p.tamanho ?? '?'}/{p.maximo}, esperando {p.esperando ?? 0}</span>)}
    </p>}
    {result && <Alert inline kind="ok">{result}</Alert>}
    {(error || (loadError && !data)) && <Alert inline kind="error">{error || 'Não foi possível consultar as conexões do banco.'}</Alert>}
    {dialog}
  </section>;
}

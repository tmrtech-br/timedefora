'use client';

import { useCallback, useEffect, useState } from 'react';
import { Activity, RefreshCw, SlidersHorizontal } from 'lucide-react';
import { Alert } from '@/components/ui';
import { get } from '@/lib/api';
import { buildVideoQualityView, type ConsoleVideoQuality } from '@/lib/video-quality';
import styles from './VideoQualityPanel.module.css';

/**
 * Painel de qualidade real × configurada para PS5 no cadastro (Card #353).
 * Nunca inventa números: em sessão ativa mostra o medido no agente; sem sessão, identifica o que é configurado.
 */
export default function VideoQualityPanel({
  consoleId,
  scope,
  agentId,
  disabled = false,
}: {
  consoleId: string;
  scope: 'admin' | 'owner';
  agentId?: string;
  disabled?: boolean;
}) {
  const [data, setData] = useState<ConsoleVideoQuality | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setFailed(false);
    try {
      const qs = scope === 'admin' && agentId ? `?agent_id=${encodeURIComponent(agentId)}` : '';
      const res = await get<ConsoleVideoQuality>(`/${scope}/consoles/${consoleId}/video-quality${qs}`);
      setData(res);
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, [consoleId, scope, agentId]);

  useEffect(() => {
    void load();
  }, [load]);

  const view = data ? buildVideoQualityView(data, { scope }) : null;

  return (
    <section className={styles.panel} aria-label="Qualidade de vídeo do PS5">
      <div className={styles.header}>
        <div className={styles.titleGroup}>
          <span className={styles.title}>
            {view?.statusTone === 'live'
              ? <Activity size={15} aria-hidden />
              : <SlidersHorizontal size={15} aria-hidden />}
            Qualidade de vídeo
          </span>
          {view && (
            <span className={`${styles.statusBadge} ${view.statusTone === 'live' ? styles.statusLive : ''}`}>
              <span className={styles.statusDot} aria-hidden />
              {view.statusLabel}
            </span>
          )}
          {!view && loading && <span className={styles.statusBadge}>Consultando…</span>}
        </div>
        <button
          type="button"
          className="btn sm"
          disabled={disabled || loading}
          onClick={() => void load()}
        >
          <RefreshCw size={12} aria-hidden />
          {loading ? 'Atualizando…' : 'Atualizar'}
        </button>
      </div>

      {failed && !view && (
        <p className={styles.notice} role="status">
          Não foi possível consultar a qualidade configurada ou efetiva agora. Tente atualizar novamente.
        </p>
      )}

      {view && (
        <>
          {view.alerts.length > 0 && (
            <div className={styles.alerts}>
              {view.alerts.map((alert) => (
                <Alert inline key={alert.code} kind={alert.severity === 'error' ? 'error' : 'warn'}>
                  {alert.message}
                </Alert>
              ))}
            </div>
          )}

          {view.agentNotice && (
            <p className={styles.notice} role="status">{view.agentNotice}</p>
          )}

          <p className={styles.notice}>{view.bitrateExplanation}</p>

          <div className={styles.columns}>
            <div className={styles.column}>
              <h4 className={styles.columnTitle}>{view.consoleHeading}</h4>
              <dl className={styles.list}>
                {view.consoleRows.map((row) => (
                  <div key={row.label} className={styles.row}>
                    <dt>{row.label}</dt>
                    <dd className={row.highlight === 'warn' ? styles.valWarn : row.highlight === 'ok' ? styles.valOk : undefined}>
                      {row.value}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>

            <div className={styles.column}>
              <h4 className={styles.columnTitle}>{view.playerHeading}</h4>
              <dl className={styles.list}>
                {view.playerRows.map((row) => (
                  <div key={row.label} className={styles.row}>
                    <dt>{row.label}</dt>
                    <dd className={row.highlight === 'warn' ? styles.valWarn : row.highlight === 'ok' ? styles.valOk : undefined}>
                      {row.value}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          </div>
        </>
      )}

      <p className={styles.footnote}>
        Sem vibração, gatilhos adaptativos e microfone na rota PSN.
      </p>
    </section>
  );
}

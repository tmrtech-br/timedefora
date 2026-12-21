import type { VideoStats } from './ConsoleVideo';

export default function SessionMetrics({ metrics, shown = [] }: { metrics: Partial<VideoStats>; shown?: (keyof VideoStats)[] }) {
  const entries: [keyof VideoStats, string, string][] = [
    ['fps', 'FPS', ''], ['rtt_ms', 'Atraso (RTT)', ' ms'], ['jitter_ms', 'Jitter', ' ms'],
    ['bitrate_kbps', 'Taxa', ' kbps'], ['packet_loss_pct', 'Perda', '%'],
  ];
  return <section className="session-metrics" aria-label="Métricas da conexão">
    <strong>Métricas da conexão</strong>
    <dl>{entries.filter(([key]) => !shown.includes(key)).map(([key, label, unit]) => <div key={key}>
      <dt>{label}</dt><dd>{metrics[key] == null ? 'não disponível' : `${metrics[key]}${unit}`}</dd>
    </div>)}</dl>
    <p>Valores medidos pelo navegador e pelo agente do console; sem medição aparece “não disponível”.</p>
  </section>;
}

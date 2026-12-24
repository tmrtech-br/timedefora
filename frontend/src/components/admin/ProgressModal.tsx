'use client';

import StepWindow, { type Step } from '@/components/steps/StepWindow';
export const CONSOLE_TESTS: [string, string][] = [
  ['discover', 'Descobrir console'], ['pair', 'Parear'], ['psn_auth', 'Testar autenticação PSN'],
  ['connection', 'Testar conexão'], ['video_audio', 'Testar imagem e áudio'],
  ['controls', 'Testar controles'], ['heartbeat', 'Verificar heartbeat'], ['latency', 'Medir latência'],
];

export type DiagnosticOutcome = 'running' | 'passed' | 'failed' | 'cancelled';

const HEADING: Record<Exclude<DiagnosticOutcome, 'running'>, string> = { passed: 'Aprovado', failed: 'Reprovado', cancelled: 'Cancelado' };
/** Aviso "demorando" (decisão do dono): 90 s sem mudar de etapa; 3 min na conexão pela PSN. */
const SLOW_MS = 90_000;
const SLOW_PSN_MS = 180_000;

export function ProgressModal({ tests, status, error, outcome = 'running', psn = false, onCancel, onClose, onRetry, retryDisabled }: {
  tests: Step[]; status: string; error?: string; outcome?: DiagnosticOutcome; psn?: boolean;
  onCancel?: () => void; onClose: () => void; onRetry?: () => void; retryDisabled?: boolean;
}) {
  const running = outcome === 'running';
  const done = tests.filter((test) => !['Na fila', 'Em execução', 'Não executado'].includes(test.pill)).length;
  const current = tests.find((test) => test.kind === 'run')?.id ?? '';
  const failed = tests.find((test) => test.kind === 'fail');
  return <StepWindow title="Diagnóstico do console"
    heading={running ? 'Em andamento' : HEADING[outcome]} message={status}
    error={error ?? (!running && failed?.detail ? `${failed.label}: ${failed.detail}` : undefined)}
    warning={running ? 'Durante os testes, não mexa no console nem no controle.' : undefined}
    progressLabel="Progresso do diagnóstico" done={done} total={tests.length} steps={tests}
    running={running} slowAfter={psn && current === 'connection' ? SLOW_PSN_MS : SLOW_MS} slowKey={`${current}/${done}`}
    still={!running} onDismiss={running ? undefined : onClose}
    actions={running
      ? onCancel && <button type="button" className="btn" data-autofocus onClick={onCancel}>Cancelar</button>
      : <>
        <button type="button" className="btn" data-autofocus onClick={onClose}>Fechar</button>
        {onRetry && outcome !== 'passed' && <button type="button" className="btn primary" disabled={retryDisabled} onClick={onRetry}>Testar de novo</button>}
      </>} />;
}

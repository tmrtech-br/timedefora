export type PreparationStage =
  | 'device_validated'
  | 'session_created'
  | 'console_join'
  | 'control_ack'
  | 'media_video';

/** Referência informativa do contrato do card 561 (estimativa, sem promessa nem prazo). */
export const PREPARATION_STAGE_ESTIMATE = 'O preparo costuma levar 30 a 45 s';

/**
 * Etapas reais expostas pela API em `preparation.stage` (PR 811).
 * Valores fora desta lista fechada devem ser ignorados.
 */
export const PREPARATION_STAGE_LABELS: Readonly<Record<PreparationStage, string>> = {
  device_validated: 'Verificando o console',
  session_created: 'Chamando o console',
  console_join: 'Console respondeu, conectando',
  control_ack: 'Estabelecendo a conexão',
  media_video: 'Recebendo a imagem e abrindo o jogo',
};

export function getPreparationStageLabel(stage?: string | null): string | null {
  if (typeof stage !== 'string') return null;
  if (!Object.prototype.hasOwnProperty.call(PREPARATION_STAGE_LABELS, stage)) return null;
  return PREPARATION_STAGE_LABELS[stage as PreparationStage];
}

'use client';

import { useEffect, useState } from 'react';
import { getPreparationStageLabel, PREPARATION_STAGE_ESTIMATE } from '@/lib/preparationStage';
import styles from './PreparationLoading.module.css';

const phrases = [
  'Prepare o controle para a partida.',
  'Confira o volume dos seus fones.',
  'Ajeite o assento e fique à vontade.',
  'Deixe o controle por perto.',
  'Vale dar uma pausa para beber água.',
  'Que tal alongar os dedos?',
  'Escolha um volume confortável.',
  'Aproveite para ajustar a posição da tela.',
  'Deixe tudo ao alcance das mãos.',
  'Confira a bateria do controle.',
  'Tudo pronto do seu lado?',
  'Seu tempo de jogo ainda não começou.',
  'Dica: use uma conexão estável para evitar travamentos.',
  'Dica: se puder, prefira cabo de rede em vez de Wi-Fi.',
  'Dica: no Wi-Fi, fique perto do roteador.',
  'Dica: use Wi-Fi 5 GHz ou 6 GHz com bom sinal.',
  'Dica: evite downloads e transmissões simultâneas na rede.',
  'Dica: feche apps em segundo plano que consomem banda.',
  'Dica: conecte e teste o controle antes de entrar.',
  'Dica: mantenha o navegador sempre atualizado.',
];

function shuffled(previous?: string) {
  const items = [...phrases];
  for (let index = items.length - 1; index > 0; index--) {
    const other = Math.floor(Math.random() * (index + 1));
    [items[index], items[other]] = [items[other], items[index]];
  }
  if (items.at(-1) === previous) {
    const last = items.length - 1;
    [items[0], items[last]] = [items[last], items[0]];
  }
  return items;
}

export default function PreparationLoading({ stage }: { stage?: string | null } = {}) {
  const [phrase, setPhrase] = useState<string>();
  const stageLabel = getPreparationStageLabel(stage);

  useEffect(() => {
    let remaining = shuffled();
    let previous: string | undefined;
    function advance() {
      if (!remaining.length) remaining = shuffled(previous);
      previous = remaining.pop();
      setPhrase(previous);
    }
    advance();
    const timer = window.setInterval(advance, 3400);
    return () => window.clearInterval(timer);
  }, []);

  return <div className={styles.root}>
    <div className={styles.liveRegion} aria-live="polite" aria-atomic="true">
      {stageLabel && (
        <div className={styles.stage} data-stage={stage}>
          <span className={styles.stageLabel}>
            <span className={styles.stageDot} aria-hidden="true" />
            <span>{stageLabel}</span>
          </span>
          <span className={styles.estimate}>{PREPARATION_STAGE_ESTIMATE}</span>
        </div>
      )}
    </div>
    <div className={styles.ambient} aria-hidden="true">
      <div className={styles.loader}><span /><span /><span /></div>
      <div className={styles.phrase}>
        {phrase && <span key={phrase}>{phrase}</span>}
      </div>
    </div>
  </div>;
}

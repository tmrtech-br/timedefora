// Card 555: traduz RTT, jitter e FPS medidos pelo navegador em boa / instável / fraca, sem falso alarme.
export type QualityLevel = 'good' | 'unstable' | 'weak';
export type QualityCause = 'delay' | 'jitter' | 'fps';
export type QualitySample = { rtt_ms: number | null; jitter_ms: number | null; fps: number | null };
type Grade = { rank: number; cause: QualityCause | null };
export type QualityState = { level: QualityLevel | null; cause: QualityCause | null; seen: number; recent: Grade[] };

export const QUALITY_TIPS: Record<QualityCause, string> = {
  delay: 'Feche outros downloads na sua rede.',
  jitter: 'Aproxime-se do roteador ou use cabo.',
  fps: 'A imagem está falhando. Se continuar, fale com o suporte.',
};
export const INITIAL_QUALITY: QualityState = { level: null, cause: null, seen: 0, recent: [] };

const LEVELS: QualityLevel[] = ['good', 'unstable', 'weak'];
// Uma amostra a cada 2 s: 10 s de aquecimento; alarma com 4 das últimas 5 ruins; só melhora com 5 seguidas melhores.
const WARMUP = 5, WINDOW = 5, BAD_TO_ALARM = 4;
// [entra em instável, sai de instável, entra em fraca, sai de fraca]; no FPS, menor é pior.
const LIMITS: Record<QualityCause, [number, number, number, number]> = {
  delay: [120, 100, 200, 170],
  jitter: [30, 20, 60, 45],
  fps: [24, 27, 15, 18],
};

function grade(sample: QualitySample, current: number): Grade {
  const values: [QualityCause, number | null][] = [['delay', sample.rtt_ms], ['jitter', sample.jitter_ms], ['fps', sample.fps]];
  let out: Grade = { rank: 0, cause: null };
  for (const [cause, value] of values) {
    if (value == null) continue;
    const [enter1, exit1, enter2, exit2] = LIMITS[cause];
    const worse = (limit: number) => (cause === 'fps' ? value < limit : value >= limit);
    // Histerese: quem já está no nível só sai dele quando passa do limite de saída.
    const rank = worse(current >= 2 ? exit2 : enter2) ? 2 : worse(current >= 1 ? exit1 : enter1) ? 1 : 0;
    if (rank > out.rank) out = { rank, cause };
  }
  return out;
}

export const QUALITY_STORAGE_KEY = 'tdf.connection_quality';
type Store = Pick<Storage, 'getItem' | 'setItem'>;

/** Preferência por aparelho; desligado por padrão até a pessoa ligar. */
export function readQualityPreference(store: () => Store): boolean {
  try { return store().getItem(QUALITY_STORAGE_KEY) === '1'; } catch { return false; }
}
export function writeQualityPreference(store: () => Store, on: boolean): void {
  try { store().setItem(QUALITY_STORAGE_KEY, on ? '1' : '0'); } catch { /* vale só nesta tela */ }
}

/** Sem vídeo ao vivo (reconectando) recomeça; com a aba escondida o FPS cai sem culpa da rede. */
export function advanceQuality(state: QualityState, stats: QualitySample | null, hidden: boolean): QualityState {
  if (!stats) return INITIAL_QUALITY;
  return hidden ? state : nextQuality(state, stats);
}

export function nextQuality(state: QualityState, sample: QualitySample): QualityState {
  if (sample.rtt_ms == null && sample.jitter_ms == null && sample.fps == null) return state;
  const seen = state.seen + 1;
  if (seen <= WARMUP) return { ...INITIAL_QUALITY, seen };
  const current = state.level ? LEVELS.indexOf(state.level) : 0;
  const recent = [...state.recent, grade(sample, current)].slice(-WINDOW);
  let rank = current;
  let cause = state.cause;
  const sustained = [2, 1].find((level) => recent.filter((g) => g.rank >= level).length >= BAD_TO_ALARM) ?? 0;
  if (sustained > current) rank = sustained;
  else if (recent.length === WINDOW && recent.every((g) => g.rank < current)) rank = Math.max(...recent.map((g) => g.rank));
  // Causa: a mais frequente entre as amostras que sustentam o nível.
  const causes = recent.filter((g) => rank > 0 && g.rank >= rank).map((g) => g.cause);
  if (rank === 0) cause = null;
  // A dica não troca a cada amostra: fica enquanto o nível for o mesmo e a causa ainda aparecer.
  else if (causes.length && !(rank === current && causes.includes(state.cause))) cause = causes.sort((a, b) => causes.filter((c) => c === b).length - causes.filter((c) => c === a).length)[0];
  return { level: LEVELS[rank], cause, seen, recent };
}

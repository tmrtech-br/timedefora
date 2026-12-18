/** MEL-0062: atraso em teste, desligado por padrão; mouse direto ligado por padrão.
 *  Ligar: ?atraso=40 (buffer de vídeo em ms) e ?mousedireto=1. Desligar: ?atraso=off e ?mousedireto=off.
 *  Separação A/V ligada por padrão; ?semsinc=off desliga e grava a escolha;
 *  ?semsinc=1 volta a separar os stream ids de áudio/vídeo no SDP.
 *  Mouse a cada 16 ms ligado por padrão; ?mouserapido=off restaura 32 ms,
 *  ?mouserapido=1 religa. A escolha fica gravada neste navegador. */
/** MEL-0078: ?videonativo=1 liga; ?videonativo=off desliga (padrão).
 * Escolha persistida em lp_tuning_videonativo. Limite em pixels fisicos:
 * dimensoes recebidas / devicePixelRatio, evitando ampliar também em telas Retina.
 * CSS mantem contain para permitir reducao e centralizacao sobre fundo preto. */
export type Tuning = { jitterMs: number | null; rawMouse: boolean; separateAudio: boolean; fastMouse: boolean; nativeVideo: boolean; fastAxes: boolean };

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
const JITTER = 'lp_tuning_atraso';
const RAW = 'lp_tuning_mousedireto';
const SEPARATE_AUDIO = 'lp_tuning_semsinc';
const FAST_MOUSE = 'lp_tuning_mouserapido';
const NATIVE_VIDEO = 'lp_tuning_videonativo';
const FAST_AXES = 'lp_tuning_eixorapido';

export function readTuning(search: string, store: Store | null): Tuning {
  const query = new URLSearchParams(search);
  const read = (param: string, key: string, persistOff = false) => {
    const value = query.get(param);
    try {
      if (value === 'off' && !persistOff) store?.removeItem(key);
      else if (value !== null) store?.setItem(key, value);
      return value === 'off' && !persistOff ? null : value ?? store?.getItem(key) ?? null;
    } catch { return value === 'off' && !persistOff ? null : value; }   // armazenamento indisponível
  };
  const jitter = read('atraso', JITTER);
  const ms = jitter === null || jitter.trim() === '' ? NaN : Number(jitter);
  const separateAudio = read('semsinc', SEPARATE_AUDIO, true);
  const rawMouse = read('mousedireto', RAW, true);
  const fastMouse = read('mouserapido', FAST_MOUSE, true);
  return {
    jitterMs: ms >= 0 && ms <= 1000 ? ms : null,
    rawMouse: rawMouse === null || rawMouse === '1',
    separateAudio: separateAudio === null || separateAudio === '1',
    fastMouse: fastMouse === null || fastMouse === '1',
    nativeVideo: read('videonativo', NATIVE_VIDEO) === '1',
    fastAxes: read('eixorapido', FAST_AXES) === '1',  // MEL-0132: desligado por padrão até medir
  };
}

export function currentTuning(): Tuning {
  if (typeof window === 'undefined') return { jitterMs: null, rawMouse: false, separateAudio: false, fastMouse: false, nativeVideo: false, fastAxes: false };
  let store: Store | null = null;
  try { store = window.localStorage; } catch { /* navegação privada */ }
  return readTuning(window.location.search, store);
}

/** Experimento de sincronismo: separa apenas stream ids compartilhados com vídeo.
 * Preserva track ids, SSRCs, cname, BUNDLE e os separadores de linha originais. */
export function separateAudioMsid(sdp: string, enabled: boolean): string {
  if (!enabled) return sdp;
  const lines = sdp.split(/(\r\n|\n|\r)/);
  const msid = /^(a=(?:ssrc:\d+[ \t]+)?msid:)([^ \t\r\n]+)/;
  const used = new Set<string>();
  const videoIds = new Set<string>();
  let media = '';
  for (const line of lines) {
    if (line.startsWith('m=')) media = line.slice(2).split(/[ \t]/)[0];
    const id = line.match(msid)?.[2];
    if (id) {
      used.add(id);
      if (media === 'video') videoIds.add(id);
    }
    if (/^a=msid-semantic:[ \t]*WMS(?:[ \t]|$)/.test(line)) {
      line.trim().split(/[ \t]+/).slice(1).forEach(token => used.add(token));
    }
  }
  const replacements = new Map<string, string>();
  media = '';
  const rewritten = lines.map(line => {
    if (line.startsWith('m=')) media = line.slice(2).split(/[ \t]/)[0];
    if (media !== 'audio') return line;
    return line.replace(msid, (match, prefix: string, id: string) => {
      if (id === '-' || !videoIds.has(id)) return match;
      let replacement = replacements.get(id);
      if (!replacement) {
        replacement = 'lp-semsinc-audio';
        let suffix = 1;
        while (used.has(replacement)) replacement = `lp-semsinc-audio-${suffix++}`;
        used.add(replacement);
        replacements.set(id, replacement);
      }
      return prefix + replacement;
    });
  });
  if (!replacements.size) return sdp;
  // WMS explícito precisa anunciar também os novos streams; WMS * já os inclui.
  return rewritten.map(line => {
    if (!/^a=msid-semantic:[ \t]*WMS(?:[ \t]|$)/.test(line)) return line;
    if (line.trim().split(/[ \t]+/).includes('*')) return line;
    return line + ' ' + [...replacements.values()].join(' ');
  }).join('');
}

/** Alvo menor para a fila de vídeo/áudio do navegador; sem suporte, não faz nada. */
export function applyJitterTarget(receiver: unknown, ms: number | null, experiment?: { userAgent: string; search: string; kind: string }): void {
  if (!receiver || typeof receiver !== 'object') return;
  const androidVideo = experiment?.kind === 'video' && /Android/i.test(experiment.userAgent)
    && new URLSearchParams(experiment.search).get('androidplayout') === '1';
  const target = androidVideo ? 0 : ms;
  if (target !== null && 'jitterBufferTarget' in receiver) {
    try { (receiver as { jitterBufferTarget: number }).jitterBufferTarget = target; } catch { /* valor recusado */ }
  }
  if (androidVideo && 'playoutDelayHint' in receiver) {
    try { (receiver as { playoutDelayHint: number }).playoutDelayHint = 0; } catch { /* valor recusado */ }
  }
}

/** Prende o ponteiro; com `raw`, sem a aceleração do sistema, voltando ao modo comum se não houver suporte. */
export function lockPointer(element: Element | null, raw: boolean): void {
  if (!element?.requestPointerLock) return;
  if (!raw) { element.requestPointerLock(); return; }
  const request = element.requestPointerLock.bind(element) as (options?: { unadjustedMovement: boolean }) => unknown;
  try {
    const result = request({ unadjustedMovement: true });
    if (result instanceof Promise) result.catch((error: Error) => { if (error.name === 'NotSupportedError') request(); });
  } catch { request(); }
}

/** Limite CSS para um pixel recebido por pixel fisico; sem metadados, aguarda em preto. */
export function nativeVideoSize(width: number, height: number, devicePixelRatio: number) {
  const ratio = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? devicePixelRatio : 1;
  return { maxWidth: (Number.isFinite(width) && width > 0 ? width / ratio : 0) + 'px',
    maxHeight: (Number.isFinite(height) && height > 0 ? height / ratio : 0) + 'px' };
}

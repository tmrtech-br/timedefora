// Executar como Snippet do DevTools ANTES de abrir o player; uma aba/sessão.
// Somente contadores de vídeo: não coleta SDP, IP, cookies ou credenciais.
(() => {
  if (window.n8Capture) throw new Error('Captura já instalada; recarregue a aba.');
  const peers = [], rows = [];
  const Original = window.RTCPeerConnection;
  window.RTCPeerConnection = new Proxy(Original, {
    construct(target, args) {
      const pc = new target(...args);
      peers.push(pc);
      return pc;
    }
  });
  const fields = ['framesDecoded', 'freezeCount', 'jitterBufferDelay', 'jitterBufferEmittedCount'];
  let timer, busy = false, ssrc;
  const localTime = () => {
    const d = new Date();
    return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,23);
  };
  async function sample() {
    if (busy) return;
    busy = true;
    try {
      const pc = peers.filter(p => p.connectionState === 'connected').at(-1);
      if (!pc) return;
      const stats = await pc.getStats();
      const inbound = [...stats.values()].filter(r => r.type === 'inbound-rtp' &&
        (r.kind === 'video' || r.mediaType === 'video'));
      if (inbound.length !== 1) throw new Error('Esperado um único inbound de vídeo.');
      const r = inbound[0];
      if (ssrc !== undefined && ssrc !== r.ssrc) throw new Error('SSRC mudou: invalide e repita a coleta.');
      if (fields.some(f => !Number.isFinite(r[f]))) throw new Error('Chrome não expõe todos os contadores exigidos.');
      ssrc = r.ssrc;
      rows.push([localTime(), ...fields.map(f => r[f])]);
    } catch (error) {
      console.error('N8: coleta inválida', error.message);
      clearInterval(timer);
    } finally { busy = false; }
  }
  window.n8Capture = {
    start() { if (timer) throw new Error('Já iniciada'); sample(); timer = setInterval(sample, 1000); },
    async stop(label) {
      clearInterval(timer); await sample();
      const csv = [['time', ...fields], ...rows].map(r => r.join(',')).join('\n');
      const url = URL.createObjectURL(new Blob([csv], {type: 'text/csv'}));
      const a = document.createElement('a'); a.href = url; a.download = `n8-${label}-browser.csv`; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      return {samples: rows.length, first: rows[0]?.[0], last: rows.at(-1)?.[0]};
    }
  };
  console.info('N8 instalado. Abra uma sessão, execute n8Capture.start() e depois await n8Capture.stop("A720-r1").');
})();

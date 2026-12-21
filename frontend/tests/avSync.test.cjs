const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports = {}, globals = {}) {
  const context = { exports: {}, URLSearchParams, performance, require: name => {
    if (name === '@/lib/ice-diagnostics') return load('lib/ice-diagnostics.ts');
    if (name === '@/lib/video-diagnostics') return load('lib/video-diagnostics.ts');
    if (name === '@/lib/consoleConnectionText') return load('lib/consoleConnectionText.ts');
    if (name === '@/lib/reconnect-diagnostics') return { recordReconnectEvent() {} };
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  }, ...globals };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, context);
  return context.exports;
}
const tuning = load('lib/tuning.ts');
const lines = [
  'v=0', 'a=group:BUNDLE 0 1 2', 'a=msid-semantic:WMS *',
  'm=video 9 UDP/TLS/RTP/SAVPF 96', 'a=mid:0', 'a=msid:shared video-track',
  'a=ssrc:111 cname:same-cname', 'a=ssrc:111 msid:shared video-track',
  'a=ssrc:112 msid:shared video-track',
  'm=audio 9 UDP/TLS/RTP/SAVPF 111', 'a=mid:1', 'a=msid:shared audio-track',
  'a=ssrc:222 cname:same-cname', 'a=ssrc:222 msid:shared audio-track',
  'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'a=mid:2', '',
];
const sdp = lines.join('\r\n');

test('semsinc: ligado por padrão, persistência por navegador e off gravado', () => {
  const data = new Map();
  const store = { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) };
  assert.equal(tuning.readTuning('', store).separateAudio, true);
  assert.equal(tuning.readTuning('?semsinc=1', store).separateAudio, true);
  assert.equal(tuning.readTuning('', store).separateAudio, true);
  assert.equal(tuning.readTuning('', null).separateAudio, true);
  assert.equal(tuning.readTuning('?semsinc=off', store).separateAudio, false);
  assert.equal(data.get('lp_tuning_semsinc'), 'off');
  assert.equal(tuning.readTuning('', store).separateAudio, false);
  for (const value of ['0', 'true', '', '2']) assert.equal(tuning.readTuning(`?semsinc=${value}`, store).separateAudio, false);
  const denied = { getItem() { throw Error(); }, setItem() { throw Error(); }, removeItem() { throw Error(); } };
  assert.equal(tuning.readTuning('?semsinc=1', denied).separateAudio, true);
  assert.equal(tuning.readTuning('?semsinc=off', denied).separateAudio, false);
  assert.equal(tuning.currentTuning().separateAudio, false);
});

test('semsinc: altera somente stream ids do áudio, preservando bytes restantes e finais de linha', () => {
  for (const eol of ['\r\n', '\n']) for (const trailing of [true, false]) {
    const input = (trailing ? lines : lines.slice(0, -1)).join(eol);
    assert.equal(tuning.separateAudioMsid(input, false), input);
    const output = tuning.separateAudioMsid(input, true);
    const id = output.match(/a=msid:(\S+) audio-track/)[1];
    assert.notEqual(id, 'shared');
    assert.equal(output, input.replace('a=msid:shared audio-track', `a=msid:${id} audio-track`)
      .replace('a=ssrc:222 msid:shared audio-track', `a=ssrc:222 msid:${id} audio-track`));
    assert.equal(tuning.separateAudioMsid(output, true), output);
  }
});

test('semsinc: suporta áudio primeiro, msid só no SSRC, colisão de id e WMS explícito', () => {
  const input = ['v=0', 'a=msid-semantic:WMS shared lp-semsinc-audio',
    'm=audio 9 RTP/AVP 111', 'a=ssrc:222 msid:shared audio-track', 'a=ssrc:223 msid:shared audio-track',
    'a=msid:- ungrouped', 'm=video 9 RTP/AVP 96', 'a=msid:shared video-track',
    'a=ssrc:111 msid:lp-semsinc-audio other-track', ''].join('\r\n');
  const output = tuning.separateAudioMsid(input, true);
  const id = output.match(/a=ssrc:222 msid:(\S+) audio-track/)[1];
  assert(!['shared', 'lp-semsinc-audio', '-'].includes(id));
  assert.equal(output, input.replace('WMS shared lp-semsinc-audio', `WMS shared lp-semsinc-audio ${id}`)
    .replaceAll('msid:shared audio-track', `msid:${id} audio-track`));
  for (const unchanged of ['', 'v=0\r\n', 'm=audio 9 RTP/AVP 111\na=msid:shared audio-track',
    sdp.replaceAll('msid:shared audio-track', 'msid:already-separate audio-track')]) {
    assert.equal(tuning.separateAudioMsid(unchanged, true), unchanged);
  }
});

for (const enabled of [false, true]) for (const audioFirst of [false, true]) {
  test(`ConsoleVideo: SDP antes de setRemoteDescription; áudio preservado (semsinc=${enabled}, áudio primeiro=${audioFirst})`, async () => {
    const effects = [], errors = [], received = [];
    const answer = { type: 'answer', sdp };
    let conn, plays = 0;
    class Stream { constructor(tracks) { this.tracks = [...tracks]; } }
    class Connection {
      constructor() { conn = this; this.iceGatheringState = 'complete'; this.localDescription = { sdp: 'offer' }; }
      createDataChannel() { return new EventTarget(); }
      addTransceiver() {}
      async createOffer() { return {}; }
      async setLocalDescription() {}
      async setRemoteDescription(value) { received.push(value); }
      close() {}
    }
    const jsx = (type, props) => ({ type, props });
    const component = load('components/ConsoleVideo.tsx', {
      react: { useRef: current => ({ current }), useCallback: fn => fn,
        useState: initial => [initial, value => errors.push(value)], useEffect: fn => effects.push(fn) },
      'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
      '@/lib/api': { csrfToken: () => '' },
      '@/lib/webrtc-controls': { registerWebRtcControls: () => () => {} },
      '@/lib/tuning': { ...tuning, currentTuning: () => tuning.readTuning(enabled ? '?semsinc=1' : '?semsinc=off', null) },
    }, { RTCPeerConnection: Connection, MediaStream: Stream, AbortController,
      fetch: async () => ({ ok: true, json: async () => ({ ice_servers: [], answer }) }),
      setTimeout(fn, ms) { assert.ok([20000, 35000].includes(ms), 'somente prazos de sinalização/primeiro quadro; retry inesperado'); return 1; }, clearTimeout() {},
    }).default;
    const tree = component({ sessionId: 'local-test', token: 'local-test', muted: false, onToggleSound() {} });
    const video = tree.props.children[0];
    assert.equal(video.type, 'video');
    assert.equal(video.props.muted, false);
    const element = { play: async () => { plays++; } };
    video.props.ref.current = element;
    const cleanups = effects.map(effect => effect());
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(received.length, 1, JSON.stringify(errors));
    assert.equal(received[0].type, 'answer');
    assert.equal(received[0].sdp !== sdp, enabled);
    assert.equal(answer.sdp, sdp, 'não modifica o objeto da resposta');
    const audio = { kind: 'audio', id: 'audio-track' }, visual = { kind: 'video', id: 'video-track' };
    const tracks = audioFirst ? [audio, visual] : [visual, audio];
    for (const track of tracks) conn.ontrack({ track, receiver: {}, streams: [new Stream([track])] });
    assert.deepEqual(element.srcObject.tracks, tracks);
    assert.equal(plays, 2);
    cleanups.forEach(cleanup => cleanup?.());
  });
}

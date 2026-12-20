// Card 422: teste de conexão direta com o PC do console, só com STUN e um canal de dados.
import { ApiError, post } from '@/lib/api';

export type DirectTestDeps = {
  post: <T>(path: string, body: unknown) => Promise<T>;
  createPeer: (config: RTCConfiguration) => RTCPeerConnection;
  wait: (ms: number) => Promise<void>;
};

const GATHER_MS = 4000;
const ATTEMPTS = 15;

const defaults: DirectTestDeps = {
  post: (path, body) => post(path, body),
  createPeer: (config) => new RTCPeerConnection(config),
  wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
};

/** 'failed' = a rede não conecta direto; 'unavailable' = não foi possível testar. */
export type DirectTestResult = { proof: string } | { failed: 'failed' | 'unavailable' };

export async function runDirectTest(
  reservationId: string, iceServers: RTCIceServer[], deps: DirectTestDeps = defaults,
): Promise<DirectTestResult> {
  let peer: RTCPeerConnection | null = null;
  try {
    peer = deps.createPeer({ iceServers });
    const channel = peer.createDataChannel('direct-probe');
    await peer.setLocalDescription(await peer.createOffer());
    for (let waited = 0; peer.iceGatheringState !== 'complete' && waited < GATHER_MS; waited += 100) await deps.wait(100);
    const started = await deps.post<{ answer: string; nonce: string; probe: string }>(
      `/reservations/${reservationId}/direct-test`, { sdp: peer.localDescription?.sdp });
    const send = () => { if (channel.readyState === 'open') channel.send(started.nonce); };
    channel.onopen = send;
    await peer.setRemoteDescription({ type: 'answer', sdp: started.answer });
    for (let attempt = 0; attempt < ATTEMPTS; attempt += 1) {
      await deps.wait(1000);
      send();
      try {
        return await deps.post<{ proof: string }>(
          `/reservations/${reservationId}/direct-test/confirm`, { probe: started.probe });
      } catch (error) {
        if (!(error instanceof ApiError) || error.code !== 'direct_test_pending') throw error;
      }
    }
    return { failed: 'failed' };
  } catch {
    return { failed: 'unavailable' };
  } finally {
    peer?.close();
  }
}

"""Bancada offline #358. Não abre console, não escreve configuração nem instala nada.

Requer PyAV/numpy/psutil e o telemetry.py do controlador para proteção de jogadores.
Resultados sintéticos não medem rede, PSN, qualidade HDMI ou input-to-photon.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import gc
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time

import av
import numpy as np
import psutil


def frame_at(width, height, index, fps):
    # Movimento e textura determinísticos; geração fica fora do tempo de encode.
    y, x = np.indices((height, width), dtype=np.uint16)
    a = np.empty((height * 3 // 2, width), dtype=np.uint8)
    a[:height] = 16 + ((x * 3 + y * 7 + index * 17) % 220).astype(np.uint8)
    a[height:] = 128
    f = av.VideoFrame.from_ndarray(a, format='nv12')
    f.pts, f.time_base = index, Fraction(1, fps)
    return f


def context(width, height, fps, kbps, profile='main', level='4.0', preset='p5', vbv=1, aq=True):
    c = av.CodecContext.create('h264_nvenc', 'w')
    c.width, c.height, c.pix_fmt = width, height, 'nv12'
    c.bit_rate, c.framerate, c.time_base = kbps * 1000, Fraction(fps), Fraction(1, fps)
    c.gop_size, c.max_b_frames = fps * 2, 0
    c.options = dict(profile=profile, level=level, preset=preset, tune='ull', rc='cbr',
                     zerolatency='1', **{'rc-lookahead': '0', 'delay': '0',
                     'maxrate': str(kbps * 1000), 'bufsize': str(int(kbps * 1000 * vbv)),
                     'spatial-aq': '1' if aq else '0', 'aq-strength': '8'})
    c.open()
    if c.options:
        raise RuntimeError(f'Opcoes nao consumidas: {c.options}')
    return c


class Guard:
    def __init__(self, directory):
        sys.path.insert(0, str(directory))
        import telemetry
        self.telemetry = telemetry
        self.stop = threading.Event()
        self.done = threading.Event()
        self.reason = None
        self.samples = []

    def sample(self):
        s = self.telemetry.collect_sample(interval=.1)
        production = s.get('production', {})
        gpu = s.get('gpu') or {}
        # Não usar nvenc_sessions como sinal de jogador: inclui a própria bancada.
        # UDP/logs e processos de streaming são sinais independentes do benchmark.
        active = max(production.get('active_consoles_estimate', 0),
                     production.get('streaming_process_count', 0),
                     1 if production.get('consoleagent_udp_sockets', 0) >= 2 else 0)
        self.samples.append(dict(time=time.time(), cpu=s.get('cpu'), gpu=gpu,
                                 active=active, ram=s.get('ram')))
        if not s.get('ok') or not gpu or active or (gpu.get('temp_c') or 0) >= 85:
            self.reason = f'Bancada interrompida: ok={s.get("ok")} jogador={active} temperatura={gpu.get("temp_c")}'
            self.stop.set()
        return s

    def check(self):
        if self.stop.is_set():
            raise RuntimeError(self.reason)

    def monitor(self):
        while not self.done.wait(1):
            try:
                self.sample()
            except Exception as e:
                self.reason = f'Telemetria indisponivel: {e}'
                self.stop.set()
                return


def quantile(values, q=95):
    return float(np.percentile(values, q)) if values else None


def bitstream_parameters(packets):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent'))
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    params={}
    for packet in packets:
        for kind,unit in EncodedH264Buffer.nal_units(bytes(packet)):
            header=4 if unit.startswith(b'\x00\x00\x00\x01') else 3
            payload=unit[header+1:].replace(b'\x00\x00\x03',b'\x00\x00')
            if kind==7:
                params['sps_profile_level_id']=payload[:3].hex()
            elif kind==8:
                bits=''.join(f'{b:08b}' for b in payload)
                pos=0
                # PPS: pic_parameter_set_id ue(v), seq_parameter_set_id ue(v),
                # entropy_coding_mode_flag u(1). Não inferir CABAC só do nome Main.
                for _ in range(2):
                    zeros=0
                    while bits[pos]=='0':
                        zeros+=1
                        pos+=1
                    pos+=1+zeros
                params['cabac']=bits[pos]=='1'
    return params


def run_case(guard, width, height, fps, kbps, count, seconds, profile, preset, vbv, aq):
    guard.check()
    contexts = []
    try:
        for _ in range(count):
            contexts.append(context(width, height, fps, kbps, profile, '4.2' if fps == 60 and width == 1920 else '4.0', preset, vbv, aq))
        # Os N contextos permanecem abertos antes de iniciar os N workers.
        pools = [[frame_at(width, height, i, fps) for i in range(8)] for _ in contexts]
        barrier = threading.Barrier(count)

        def worker(pair):
            c, pool = pair
            barrier.wait(timeout=20)
            start, cpu_start = time.perf_counter(), time.thread_time()
            elapsed, sizes, n, missed = [], [], 0, 0
            while time.perf_counter() - start < seconds and not guard.stop.is_set():
                f = pool[n % len(pool)]
                f.pts = n
                t = time.perf_counter()
                packets = c.encode(f)
                ms = (time.perf_counter() - t) * 1000
                elapsed.append(ms)
                sizes.extend(p.size for p in packets)
                missed += ms > 1000 / fps
                n += 1
                # Sem pacing: mede capacidade máxima, não simula o transporte.
            sizes.extend(p.size for p in c.encode(None))
            wall = time.perf_counter() - start
            return dict(frames=n, packets=len(sizes), encoded_bytes=sum(sizes), fps=n/wall,
                        encode_p50_ms=statistics.median(elapsed), encode_p95_ms=quantile(elapsed),
                        encode_max_ms=max(elapsed), over_frame_budget=missed,
                        cpu_core_percent=100*(time.thread_time()-cpu_start)/wall,
                        wall_s=wall, dropped_by_bench=0,
                        kbps_at_nominal_fps=sum(sizes)*8*fps/n/1000,
                        largest_packet_bytes=max(sizes, default=0))
        p = psutil.Process()
        cpu_start, t = sum(p.cpu_times()[:2]), time.perf_counter()
        with ThreadPoolExecutor(count) as executor:
            rows = list(executor.map(worker, zip(contexts, pools)))
        return dict(width=width, height=height, fps=fps, kbps=kbps, sessions=count,
                    profile=profile, preset=preset, vbv_seconds=vbv, aq=aq, workers=rows,
                    process_cpu_core_percent=100*(sum(p.cpu_times()[:2])-cpu_start)/(time.perf_counter()-t))
    finally:
        contexts.clear()
        gc.collect()


def matrix(guard):
    rows = []
    for width, height, fps in ((1280, 720, 30), (1280, 720, 60), (1920, 1080, 30), (1920, 1080, 60)):
        for profile in ('baseline', 'main', 'high'):
            for level in ('3.1', '3.2', '4.0', '4.1', '4.2'):
                guard.check()
                row = dict(width=width, height=height, fps=fps, profile=profile, level=level)
                try:
                    c = context(width, height, fps, 8000, profile, level)
                    packets = [p for i in range(3) for p in c.encode(frame_at(width, height, i, fps))]
                    packets.extend(c.encode(None))
                    d = av.CodecContext.create('h264', 'r')
                    frames = [f for p in packets for f in d.decode(p)] + list(d.decode(None))
                    # SPS lido pelo decoder, não apenas opções aceitas por open().
                    row.update(ok=len(frames) == 3, decoded_profile=d.profile,
                               decoded_width=d.width, decoded_height=d.height,
                               sps_prefixes=[bytes(p).hex()[:160] for p in packets[:1]])
                    row.update(bitstream_parameters(packets))
                    del c, d, frames, packets
                except (av.FFmpegError, ValueError, RuntimeError) as e:
                    row.update(ok=False, error=str(e))
                rows.append(row)
                gc.collect()
    return rows


def decode_cost(guard, fps):
    guard.check()
    c = context(1920, 1080, fps, 10000, level='4.2' if fps == 60 else '4.0')
    packets = [p for i in range(fps * 2) for p in c.encode(frame_at(1920, 1080, i, fps))]
    packets.extend(c.encode(None))
    del c
    results = []
    for _ in range(3):
        guard.check()
        d = av.CodecContext.create('h264', 'r')
        # Mesma configuração default de threads do decoder PyAV.
        proc = psutil.Process()
        cpu, start, frames = sum(proc.cpu_times()[:2]), time.perf_counter(), 0
        for packet in packets:
            frames += len(d.decode(packet))
        frames += len(d.decode(None))
        wall = time.perf_counter() - start
        cpu = sum(proc.cpu_times()[:2]) - cpu
        results.append(dict(frames=frames, wall_s=wall, cpu_s=cpu, fps=frames/wall,
                            cpu_core_percent_at_nominal_fps=cpu/(frames/fps)*100,
                            cpu_host_percent_at_nominal_fps=cpu/(frames/fps)*100/psutil.cpu_count()))
        del d
    return dict(fps=fps, width=1920, height=1080, runs=results,
                input_kbps=sum(p.size for p in packets)*8/2/1000)


def live_rate(guard, governed=True):
    """Exercita o encoder do produto, confere SPS/PPS/IDR e taxa real do bitstream."""
    sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'agent'))
    from consoleagent.video_encoder import QualityNVENC
    from consoleagent.video_quality import QualityExperiment
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from types import SimpleNamespace
    c = QualityNVENC(10000,QualityExperiment(enabled=True,max_kbps=10000),
                     SimpleNamespace(parameters={'profile-level-id':'4d4028'}))
    c.frame_rate_source = lambda: 60
    rows = []
    index = 0
    started=time.monotonic()
    for stage,kbps in enumerate((4000,6000,8000,10000,4000,8000)):
        guard.check()
        if governed and stage == 5:
            while time.monotonic()-started < 11:
                guard.check()
                guard.stop.wait(.2)
        c.target_bitrate = kbps*1000
        if not governed and c.codec is not None:
            # Caracteriza o IDR da reconfiguração crua, antes de aplicar histerese.
            c.codec.bit_rate=kbps*1000
        sizes, keys, decoded = [], [], []
        decoder = av.CodecContext.create('h264','r') if index == 0 else decoder
        for j in range(125):
            data = b''.join(b'\x00\x00\x01'+unit for unit in c._encode_frame(frame_at(1280,720,index,60),False))
            kinds = [kind for kind,_ in EncodedH264Buffer.nal_units(data)]
            if 5 in kinds:
                keys.append(index)
            decoded.extend(decoder.decode(av.Packet(data)))
            sizes.append(len(data))
            index += 1
        rows.append(dict(target_kbps=kbps,actual_kbps=sum(sizes)*8*60/125/1000,
                         last_second_kbps=sum(sizes[60:])*8/1000,
                         idr_indices=keys,decoded=len(decoded),encoder_opens=c.encoder_opens,
                         recreations=c.encoder_recreations,forced_idrs=c.forced_idrs,
                         applied_bps=c.codec.bit_rate,governed=governed,
                         since_start_s=time.monotonic()-started,
                         rate_reconfigurations=c.rate_reconfigurations))
    decoder.decode(None)
    return rows


def product_check(guard):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent'))
    from consoleagent.video_encoder import QualityNVENC
    from consoleagent.video_quality import QualityExperiment
    from types import SimpleNamespace
    rows=[]
    for profile,profile_id in (('baseline','42e028'),('main','4d4028'),('high','640028')):
        for width,height,fps in ((1280,720,60),(1920,1080,30)):
            guard.check()
            c=QualityNVENC(8000,QualityExperiment(enabled=True,profile=profile),
                SimpleNamespace(parameters={'profile-level-id':profile_id}))
            c.frame_rate_source=lambda:fps
            c.target_bitrate=8000000
            packets=[]
            for i in range(5):
                data=b''.join(b'\x00\x00\x01'+n for n in c._encode_frame(frame_at(width,height,i,fps),False))
                packets.append(av.Packet(data))
            decoder=av.CodecContext.create('h264','r')
            decoded=[f for p in packets for f in decoder.decode(p)]
            decoded.extend(decoder.decode(None))
            params=bitstream_parameters(packets)
            rows.append(dict(width=width,height=height,fps=fps,profile=profile,
                encoder=c.codec.name,frames_decoded=len(decoded),decoded_profile=decoder.profile,
                decoded_size=[decoder.width,decoder.height],parameters=params,
                encoder_opens=c.encoder_opens,recreations=c.encoder_recreations))
            if len(decoded)!=5 or c.codec.name!='h264_nvenc' or params['cabac']!=(profile!='baseline'):
                raise RuntimeError('Encoder do produto nao gerou os parametros esperados.')
            del c,decoder,packets,decoded
            gc.collect()
    return rows


def pipeline(guard, seconds):
    """Decode software + conversão NV12 + encoder real, relógio 720p60.

    Salta frames atrasados como uma origem latest-frame; os saltos são métricas
    da bancada. Sem RTP/UDP/RTCP, não diagnostica sozinho perdas do navegador.
    """
    sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'agent'))
    from consoleagent.video_encoder import QualityNVENC, HardwareH264
    from consoleagent.video_quality import QualityExperiment
    from types import SimpleNamespace
    source = context(1280,720,60,10000)
    packets = [p for i in range(60) for p in source.encode(frame_at(1280,720,i,60))]
    packets.extend(source.encode(None))
    del source
    rows = []
    for kind in ('legacy','quality'):
        for kbps in (4000,6000,8000,10000):
            guard.check()
            c = HardwareH264(kbps,None,'nvenc',True) if kind=='legacy' else QualityNVENC(kbps,
                QualityExperiment(enabled=True,max_kbps=max(8000,kbps)),
                SimpleNamespace(parameters={'profile-level-id':'4d4028'}))
            c.frame_rate_source = lambda:60
            decoder = av.CodecContext.create('h264','r')
            # Inicializar decoder no IDR; repetir fluxo completo preserva referencias.
            clock, index, dropped, frames, sizes = time.perf_counter(),0,0,0,[]
            timings, decode_ms, keyframes = [],[],0
            proc=psutil.Process()
            cpu=sum(proc.cpu_times()[:2])
            from remoteplay.media.encoded_h264 import EncodedH264Buffer
            while time.perf_counter()-clock < seconds and not guard.stop.is_set():
                due=clock+index/60
                wait=due-time.perf_counter()
                if wait>0:
                    time.sleep(wait)
                p=packets[index%60]
                t=time.perf_counter()
                decoded=decoder.decode(p)
                decode_ms.append((time.perf_counter()-t)*1000)
                if not decoded:
                    index+=1
                    continue
                lag=max(0,time.perf_counter()-due)
                if lag>1/60:
                    # Não remover pacotes comprimidos (corromperia referências).
                    # Descarta apenas o frame já decodificado enquanto recupera o relógio.
                    dropped+=1
                    index+=1
                    continue
                f=decoded[0]
                f.pts,f.time_base=index,Fraction(1,60)
                c.target_bitrate=kbps*1000
                t=time.perf_counter()
                nal=list(c._encode_frame(f,False))
                timings.append((time.perf_counter()-t)*1000)
                data=b''.join(b'\x00\x00\x01'+n for n in nal)
                keyframes+=any(k==5 for k,_ in EncodedH264Buffer.nal_units(data))
                sizes.append(len(data))
                frames+=1
                index+=1
            elapsed=time.perf_counter()-clock
            rows.append(dict(kind=kind,kbps=kbps,wall_s=elapsed,frames=frames,
                 fps=frames/elapsed,dropped_latest_frame=dropped,
                 encode_p50_ms=statistics.median(timings),encode_p95_ms=quantile(timings),
                 decode_p95_ms=quantile(decode_ms),actual_kbps=sum(sizes)*8/elapsed/1000,
                 process_cpu_core_percent=100*(sum(proc.cpu_times()[:2])-cpu)/elapsed,
                 recreations=c.encoder_recreations,forced_idrs=c.forced_idrs,keyframes=keyframes))
            del c,decoder
            gc.collect()
    guard.check()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--telemetry-dir', type=Path, default=Path(r'E:\LocadoraOnline\_orchestrator'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--phase', choices=('capacity','tuning','pipeline','policy','matrix','product'), default='capacity')
    args = parser.parse_args()
    if args.seconds < 2:
        parser.error('--seconds deve ser >= 2')
    guard = Guard(args.telemetry_dir)
    initial = guard.sample()
    guard.check()
    verdict = guard.telemetry.classify_pressure(initial)
    if verdict['pressure_level'] != 'normal' or initial['production']['active_game_sessions']:
        raise RuntimeError(f'Inicio bloqueado: {verdict}')
    result = dict(av=av.__version__, python=sys.version, libraries=av.library_versions,
                  script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  encoder_sha256=hashlib.sha256((Path(__file__).resolve().parents[1]/'agent/consoleagent/video_encoder.py').read_bytes()).hexdigest(),
                  nvidia_smi=subprocess.run(['nvidia-smi'], capture_output=True, text=True, timeout=10).stdout,
                  started=time.time(), seconds=args.seconds, initial_verdict=verdict,
                  matrix=[], cases=[], decode=[], limitations='Synthetic, unpaced, no network, no console, no input latency')
    monitor = threading.Thread(target=guard.monitor, daemon=True)
    monitor.start()
    def save():
        result['samples'] = guard.samples
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    try:
        if args.phase == 'product':
            result['product']=product_check(guard)
            result['complete']=True
            return
        if args.phase == 'matrix':
            result['matrix']=matrix(guard)
            result['complete']=True
            return
        if args.phase == 'policy':
            result['raw_rate'] = live_rate(guard,governed=False)
            result['governed_rate'] = live_rate(guard)
            result['complete'] = True
            return
        if args.phase == 'pipeline':
            result['pipeline'] = pipeline(guard,args.seconds)
            result['complete'] = True
            return
        if args.phase == 'tuning':
            # Alterar um parâmetro por vez na mesma carga a 6 Mbps.
            for profile,preset,vbv,aq in (('baseline','p4',.5,False),('main','p4',.5,False),
                    ('main','p4',1,False),('main','p4',1,True),('main','p5',1,True)):
                row = run_case(guard,1280,720,60,6000,1,args.seconds,profile,preset,vbv,aq)
                result['cases'].append(row)
                save()
            result['live_rate'] = live_rate(guard)
            result['complete'] = True
            return
        result['matrix'] = matrix(guard)
        save()
        for fps in (30, 60):
            result['decode'].append(decode_cost(guard, fps))
            save()
        # N sessões: uma variável (N) por rodada. High e Main já exercitados na matriz.
        for width, height, fps in ((1280,720,60),(1920,1080,30),(1920,1080,60)):
            for n in (1,2,3,5):
                row = run_case(guard, width, height, fps, 8000, n, args.seconds, 'main','p5',1,True)
                result['cases'].append(row)
                print(f'{width}x{height}@{fps} N={n}: min fps={min(w["fps"] for w in row["workers"]):.1f}', flush=True)
                save()
        # Cap 4/6/8/10: repetir baseline atual e perfil experimental com a mesma origem.
        for profile, preset, vbv, aq in (('baseline','p4',.5,False),('main','p5',1,True)):
            for kbps in (4000,6000,8000,10000):
                row = run_case(guard,1280,720,60,kbps,1,args.seconds,profile,preset,vbv,aq)
                result['cases'].append(row)
                print(f'{profile} {kbps} kbps: {row["workers"][0]["fps"]:.1f} fps', flush=True)
                save()
        result['complete'] = True
    except Exception as e:
        result['error'] = str(e)
        result['complete'] = False
        raise
    finally:
        guard.done.set()
        monitor.join(timeout=5)
        result['finished'] = time.time()
        save()


if __name__ == '__main__':
    main()

"""MEL-0101: quadro da tela do console no painel (prévia JPEG sob demanda, sem conectar nada)."""
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from consoleagent import preview  # noqa: E402
from consoleagent.config import AgentConfig  # noqa: E402
from consoleagent.server import create_app  # noqa: E402
from painel import server, services  # noqa: E402

TOKEN = 'api-para-agente-123'
H = {'Authorization': f'Bearer {TOKEN}'}


@pytest.fixture(autouse=True)
def _limpa_cache():
    preview._cache.clear()
    yield
    preview._cache.clear()


def test_jpeg_reduz_largura_e_usa_cache():
    chamadas = []

    def frame():
        chamadas.append(1)
        return Image.new('RGB', (1280, 720), (10, 20, 30))
    t = [100.0]
    a = preview.jpeg_preview('c1', frame, now=lambda: t[0])
    assert a[:2] == b'\xff\xd8'
    import io
    assert Image.open(io.BytesIO(a)).size == (480, 270)
    t[0] += 0.2
    assert preview.jpeg_preview('c1', frame, now=lambda: t[0]) == a and len(chamadas) == 1
    t[0] += 1
    preview.jpeg_preview('c1', frame, now=lambda: t[0])
    assert len(chamadas) == 2


def test_aceita_quadro_numpy_e_av():
    import av
    import numpy as np
    arr = np.zeros((360, 640, 3), dtype=np.uint8)
    assert preview.jpeg_preview('n', lambda: arr)[:2] == b'\xff\xd8'
    frame = av.VideoFrame.from_ndarray(arr, format='rgb24').reformat(format='yuv420p')
    assert preview.jpeg_preview('a', lambda: frame)[:2] == b'\xff\xd8'


def test_sem_quadro_levanta_indisponivel():
    with pytest.raises(preview.PreviewUnavailable):
        preview.jpeg_preview('c2', lambda: None)
    with pytest.raises(preview.PreviewUnavailable):
        preview.jpeg_preview('c3', lambda: object())


def test_rota_do_agente_exige_credencial_e_nao_cria_runtime():
    c = TestClient(create_app(AgentConfig(api_url='http://127.0.0.1:8000', agent_token='agente-para-api',
                                          api_to_agent_token=TOKEN, chiaki_path='Z:/nao/existe/chiaki.exe')))
    assert c.get('/v1/consoles/x/preview.jpg').status_code == 401
    assert c.get('/v1/consoles/x/preview.jpg', headers={'Authorization': 'Bearer errado'}).status_code == 401
    r = c.get('/v1/consoles/x/preview.jpg', headers=H)
    assert r.status_code == 404 and r.json()['code'] == 'no_stream'
    # continua sem runtime: a prévia nunca conecta o console
    assert c.get('/v1/consoles/x/preview.jpg', headers=H).status_code == 404


# --- painel ---------------------------------------------------------------------------------------------------
@pytest.fixture()
def painel(monkeypatch, tmp_path):
    cfg = tmp_path / 'config.json'
    cfg.write_text(json.dumps({'api_to_agent_token': 'tok-agente', 'consoles': {'ps5-481': {}}}), encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', cfg)
    srv = server.PainelServer(0, token='tok-de-teste')
    threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _get(srv, path, headers=None):
    import http.client
    conn = http.client.HTTPConnection('127.0.0.1', srv.port, timeout=5)
    conn.request('GET', path, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body, dict(r.getheaders())


def test_painel_quadro_so_com_cookie_e_console_em_sessao(painel, monkeypatch):
    visto = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return b'\xff\xd8jpeg'

    def fake_urlopen(req, timeout=0):
        visto['url'], visto['auth'] = req.full_url, req.get_header('Authorization')
        return Resp()
    monkeypatch.setattr(services.urllib.request, 'urlopen', fake_urlopen)
    uid = '6b542ada-8cb6-4106-9772-1f51709635f4'
    monkeypatch.setattr(services, 'session_state', lambda: {'sessoes': [{'id': uid, 'nome': 'ps5-481'}]})
    ok = {'Cookie': 'painel=tok-de-teste'}
    assert _get(painel, f'/api/quadro?console={uid}')[0] == 403
    assert _get(painel, '/api/quadro?console=desconhecido', ok)[0] == 404 and not visto
    status, body, headers = _get(painel, f'/api/quadro?console={uid}', ok)
    assert status == 200 and body.startswith(b'\xff\xd8') and headers['Content-Type'] == 'image/jpeg'
    assert visto['url'].endswith(f'/v1/consoles/{uid}/preview.jpg') and visto['auth'] == 'Bearer tok-agente'
    assert 'tok-agente' not in body.decode('latin-1')


def test_painel_quadro_erro_do_agente_vira_404(painel, monkeypatch):
    import urllib.error

    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, 'x', {}, None)
    monkeypatch.setattr(services.urllib.request, 'urlopen', boom)
    uid = '6b542ada-8cb6-4106-9772-1f51709635f4'
    monkeypatch.setattr(services, 'session_state', lambda: {'sessoes': [{'id': uid}]})
    assert _get(painel, f'/api/quadro?console={uid}', {'Cookie': 'painel=tok-de-teste'})[0] == 404


# --- o console não some do painel quando uma leitura do registro falha ---------------------------------------
def test_console_permanece_por_um_tempo_sem_nova_medicao(monkeypatch):
    services._vistos.clear()
    relogio = [1000.0]
    monkeypatch.setattr(services.time, 'monotonic', lambda: relogio[0])
    linha = {'age_s': 3.0, 'nome': 'ps5', 'dados': {'fps_enviado': 30}}
    assert services._com_memoria({'c1': dict(linha)})['c1']['age_s'] == 3.0
    relogio[0] += 20                                    # leitura seguinte vem vazia
    out = services._com_memoria({})
    assert out['c1']['dados'] == {'fps_enviado': 30} and 20 <= out['c1']['age_s'] <= 25
    relogio[0] += 40                                    # passou da tolerância: some de verdade
    assert services._com_memoria({}) == {}

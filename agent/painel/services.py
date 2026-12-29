"""Estado e controle dos três serviços (agente, API, túnel). Consulta só quando a página pede."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import psutil

from . import logs

HOME = Path(os.environ.get('PAINEL_HOME') or (Path(os.environ.get('LOCALAPPDATA', '.')) / 'Timedefora'))
LOGS_DIR = HOME / 'logs'
CONFIG = Path(os.environ.get('PAINEL_CONFIG') or Path(__file__).resolve().parent.parent / 'config.json')
SCRIPT = Path(__file__).with_name('Controlar-Servico.ps1')
AGENT_URL = 'http://127.0.0.1:8765/'
AGENT_PORT = 8765
API_URL = 'http://127.0.0.1:8000/health'
API_PORT = 8000
_LOOPBACK_ADDRS = {'127.0.0.1', '::1', '0.0.0.0', '::'}
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SESSION_RECENT_S = 25.0
SERVICES = ('agente', 'api', 'tunel')
ACTIONS = ('iniciar', 'parar', 'reiniciar')
NAMES = {'agente': 'Agente dos consoles', 'api': 'API do site', 'tunel': 'Túnel de acesso'}
PURPOSE = {
    'agente': 'Conversa com os consoles e leva imagem e controle ao jogador.',
    'api': 'Reservas, contas e pagamentos do site.',
    'tunel': 'Liga o site na internet a este computador.',
}

_procs: dict[int, psutil.Process] = {}
_procs_lock = threading.Lock()
_scan_lock = threading.Lock()
_action_lock = threading.Lock()
_last_action: dict = {}


def _cmdline(p: psutil.Process) -> str:
    try:
        return ' '.join(p.cmdline())
    except (psutil.Error, OSError):
        return ''


def _cached(p: psutil.Process) -> psutil.Process:
    """Mantém o objeto do processo para o percentual de CPU sair da diferença entre consultas."""
    ctime = p.create_time()
    with _procs_lock:
        known = _procs.get(p.pid)
        if known is not None:
            try:
                if known.create_time() == ctime:
                    return known
            except (psutil.Error, OSError):
                pass
        _procs[p.pid] = p
        return p


_scan_cache: dict = {'at': 0.0, 'data': {}}


def _invalidate_scan_cache() -> None:
    with _scan_lock:
        _scan_cache['at'] = 0.0


_PORT_ARG_RE = re.compile(r'(?:^|\s)--port(?:=|\s+)["\']?(\d+)["\']?(?:\s|$)')


def _is_api_cmdline(cmd: str) -> bool:
    low = cmd.lower()
    if 'uvicorn_egress.py' in low:
        return True
    if not ('uvicorn' in low and 'app.main' in low):
        return False
    m = _PORT_ARG_RE.search(low)
    return m is None or int(m.group(1)) == API_PORT


def _listening_python(ports: dict[int, str]) -> dict[str, list[psutil.Process]]:
    """Fallback por porta local para processos Python quando cmdline está inacessível (ex.: sessão 0 ou wrapper)."""
    out: dict[str, list[psutil.Process]] = {svc: [] for svc in ports.values()}
    seen: dict[str, set[int]] = {svc: set() for svc in ports.values()}
    try:
        conns = psutil.net_connections(kind='tcp')
    except (psutil.Error, OSError):
        return out
    for c in conns:
        if c.status != psutil.CONN_LISTEN or not c.laddr or not c.pid:
            continue
        svc = ports.get(c.laddr.port)
        if not svc or c.pid in seen[svc] or c.laddr.ip not in _LOOPBACK_ADDRS:
            continue
        try:
            proc = psutil.Process(c.pid)
            if (proc.name() or '').lower().startswith('python'):
                seen[svc].add(c.pid)
                out[svc].append(proc)
        except (psutil.Error, OSError):
            continue
    return out


def _watcher_from_state(api_procs: list[psutil.Process]) -> list[psutil.Process]:
    """Fallback para o vigia da API quando o cmdline está inacessível (ex.: sessão 0)."""
    try:
        data = json.loads((HOME / 'supervisor-state' / 'owner.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return []
    sup_pid = data.get('supervisor_pid') if isinstance(data, dict) else None
    if not isinstance(sup_pid, int) or sup_pid <= 0:
        return []
    try:
        sup = psutil.Process(sup_pid)
        if not sup.is_running() or not (sup.name() or '').lower().startswith(('powershell', 'pwsh')):
            return []
        cmd = _cmdline(sup)
        if cmd:
            return [sup] if 'Iniciar-Api.ps1' in cmd else []
    except (psutil.Error, OSError):
        return []
    api_pid = data.get('api_pid')
    candidates: list[psutil.Process] = list(api_procs)
    if isinstance(api_pid, int) and api_pid > 0:
        try:
            candidates.append(psutil.Process(api_pid))
        except (psutil.Error, OSError):
            pass
    for child in candidates:
        cur = child
        for _ in range(3):
            try:
                ppid = cur.ppid()
            except (psutil.Error, OSError):
                break
            if ppid == sup_pid:
                return [sup]
            if not ppid or ppid <= 0:
                break
            try:
                cur = psutil.Process(ppid)
            except (psutil.Error, OSError):
                break
    return []


def _scan(force: bool = False) -> dict[str, list[psutil.Process]]:
    """Uma única varredura da lista de processos para os quatro usos (agente, API, túnel, vigia da API).

    Só lê a linha de comando de python/powershell/cloudflared. O resultado vale 1,5 s: várias consultas seguidas
    (duas janelas abertas, por exemplo) não repetem o trabalho.
    """
    with _scan_lock:
        now = time.monotonic()
        if not force and now - _scan_cache['at'] < 1.5 and _scan_cache['data']:
            return _scan_cache['data']
        found: dict[str, list[psutil.Process]] = {'agente': [], 'api': [], 'tunel': [], 'vigias': []}
        for p in psutil.process_iter(['name', 'pid']):
            try:
                name = (p.info['name'] or '').lower()
                if name.startswith('cloudflared'):
                    found['tunel'].append(p)
                elif name.startswith('python'):
                    cmd = _cmdline(p)
                    if ' consoleagent' in ' ' + cmd:
                        found['agente'].append(p)
                    elif _is_api_cmdline(cmd):
                        found['api'].append(p)
                elif name.startswith(('powershell', 'pwsh')) and 'Iniciar-Api.ps1' in _cmdline(p):
                    found['vigias'].append(p)
            except (psutil.Error, OSError):
                continue
        missing_ports: dict[int, str] = {}
        if not found['api']:
            missing_ports[API_PORT] = 'api'
        if not found['agente']:
            missing_ports[AGENT_PORT] = 'agente'
        if missing_ports:
            for svc, procs in _listening_python(missing_ports).items():
                found[svc].extend(procs)
        if not found['vigias'] and found['api']:
            found['vigias'].extend(_watcher_from_state(found['api']))
        live_pids = {p.pid for procs in found.values() for p in procs}
        with _procs_lock:
            for pid in list(_procs):
                if pid not in live_pids:
                    _procs.pop(pid, None)
        _scan_cache.update(at=time.monotonic(), data=found)
        return found


def find_processes(service: str) -> list[psutil.Process]:
    return list(_scan()[service])


def api_watchers() -> list[psutil.Process]:
    return list(_scan()['vigias'])


def _http_ok(url: str, timeout: float = 2.5) -> tuple[bool, str]:
    try:
        with _LOCAL_OPENER.open(url, timeout=timeout) as r:  # noqa: S310 - endereço fixo local, sem proxy
            return 200 <= r.status < 300, ''
    except Exception as e:  # noqa: BLE001
        return False, type(e).__name__


def _usage(procs: list[psutil.Process]) -> dict:
    cpu = ram = 0.0
    started = None
    pids = []
    for p in procs:
        try:
            p = _cached(p)
            cpu += p.cpu_percent(interval=None)
            ram += p.memory_info().rss
            started = min(started, p.create_time()) if started else p.create_time()
            pids.append(p.pid)
        except (psutil.Error, OSError):
            continue
    cores = psutil.cpu_count() or 1
    return {'pids': pids, 'cpu_pct': round(cpu / cores, 1), 'ram_mb': round(ram / 1048576, 1), 'inicio': started,
            'uptime_s': int(time.time() - started) if started else None}


_history: dict[str, dict] = {}
FLAP_WINDOW_S = 1800
FLAP_LIMIT = 3


def observe(service: str, started: float | None, now: float | None = None) -> dict:
    """Acompanha, enquanto o painel está aberto no computador, quando o serviço caiu, voltou ou foi reiniciado.

    Guarda só na memória (nada vai para o disco). `started` é a hora de início do processo: mudou, houve reinício.
    """
    now = time.time() if now is None else now
    h = _history.setdefault(service, {'inicio': started, 'eventos': []})
    before = h['inicio']
    if before is not None and started is None:
        h['eventos'].append({'tipo': 'queda', 'em': now})
    elif before is None and started is not None and h['eventos']:
        h['eventos'].append({'tipo': 'volta', 'em': now})
    elif before is not None and started is not None and abs(started - before) > 1:
        h['eventos'].append({'tipo': 'reinicio', 'em': now})
    h['inicio'] = started
    h['eventos'] = [e for e in h['eventos'] if now - e['em'] <= 86400][-50:]
    last = h['eventos'][-1] if h['eventos'] else None
    recent = sum(1 for e in h['eventos'] if e['tipo'] in ('queda', 'reinicio') and now - e['em'] <= FLAP_WINDOW_S)
    return {'ultimo': {'tipo': last['tipo'], 'ha_s': int(now - last['em'])} if last else None,
            'recentes': recent, 'instavel': recent >= FLAP_LIMIT}


def _tunnel_detail() -> str:
    path = HOME / 'tunnel.log'
    text, _ = logs.read_tail(path, 48 * 1024)
    registered = text.count('Registered tunnel connection')
    last_err = ''
    for line in reversed(text.splitlines()):
        if ' ERR ' in line or 'error' in line.lower():
            last_err = logs.redact(line.strip())[:140]
            break
    if registered:
        return 'Conectado à Cloudflare (' + ('1 conexão registrada' if registered == 1 else f'{registered} conexões registradas') + ').'
    return last_err or 'Sem confirmação de conexão no registro.'


def service_state(service: str) -> dict:
    procs = find_processes(service)
    info = {'id': service, 'nome': NAMES[service], 'uso': PURPOSE[service]}
    info.update(_usage(procs))
    if procs and not info['pids']:
        _invalidate_scan_cache()
        procs = find_processes(service)
        info.update(_usage(procs))
    if service == 'agente':
        ok, err = _http_ok(AGENT_URL)
        if ok and not info['pids']:
            _invalidate_scan_cache()
            procs = find_processes(service)
            info.update(_usage(procs))
        info['respondendo'] = ok
        if not procs and not ok:
            state, detail = 'parado', 'O agente não está em execução: os consoles não recebem comandos.'
        else:
            state, detail = ('rodando', 'Respondendo normalmente.') if ok else ('sem_resposta', f'O processo existe, mas não responde ({err}).')
    elif service == 'api':
        ok, err = _http_ok(API_URL)
        if ok and not info['pids']:
            _invalidate_scan_cache()
            procs = find_processes(service)
            info.update(_usage(procs))
        watchers = api_watchers()
        info['vigias'] = len(watchers)
        info['respondendo'] = ok
        if not procs and not ok:
            state, detail = 'parado', 'A API está parada: o site não consegue reservar nem entrar.'
        else:
            state, detail = ('rodando', 'Respondendo normalmente.') if ok else ('sem_resposta', f'O processo existe, mas não responde ({err}).')
            if len(watchers) > 1:
                state, detail = 'atencao', 'Há mais de um vigia da API aberto: reinicie a API pelo painel para ficar com um só.'
            elif not watchers and ok:
                detail += ' Sem vigia: se cair, não volta sozinha.'
    else:
        if not procs:
            state, detail = 'parado', 'O túnel está parado: o site não alcança este computador.'
        else:
            state, detail = 'rodando', _tunnel_detail()
    info['historico'] = observe(service, info.get('inicio'))
    if info['historico']['instavel'] and state == 'rodando':
        state, detail = 'atencao', f"Reiniciou ou caiu {info['historico']['recentes']} vezes nos últimos 30 min. Veja o registro."
    info['estado'] = state
    info['detalhe'] = detail
    return info


def agent_log() -> Path | None:
    return logs.latest(LOGS_DIR, 'agent-*.log', exclude='.out.log')


def log_file(service: str) -> Path | None:
    if service == 'agente':
        return agent_log()
    if service == 'api':
        return logs.latest(LOGS_DIR, 'api-*.log', exclude='.out.log') or logs.latest(LOGS_DIR, 'api-*.out.log')
    if service == 'tunel':
        path = HOME / 'tunnel.log'
        return path if path.exists() else None
    return None


_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)


def _short(name: str) -> str:
    return name[:8] if _UUID.match(name) else name


def linked_consoles() -> list[str]:
    """Nomes dos consoles cadastrados no agente (só as chaves; senhas e chaves de acesso nunca são lidas)."""
    try:
        data = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
        consoles = data.get('consoles') or {}
        return sorted(str(k) for k in consoles) if isinstance(consoles, dict) else []
    except (OSError, ValueError):
        return []


def _menu_item(name: str, linked: bool, live: dict | None) -> dict:
    """Uma entrada do menu de consoles: cadastrado ou não, em sessão ou livre, e se há algo fora do normal."""
    data = (live or {}).get('dados') or {}
    alert = bool(live) and ((data.get('fps_enviado') or 99) < 25 or (data.get('rede_perda_max_pct') or 0) >= 1)
    return {'nome': name, 'console_id': (live or {}).get('id') or None, 'cadastrado': linked, 'estado': 'sessao' if live else 'livre', 'alerta': alert,
            'idade_s': (live or {}).get('idade_s'), 'jogador': (live or {}).get('jogador'), 'dados': data if live else None}


_vistos: dict[str, tuple[float, dict]] = {}
_vistos_lock = threading.Lock()
SESSION_GRACE_S = 45.0
_players_lock = threading.Lock()
_players_cache: dict = {'key': None, 'at': 0.0, 'players': {}}
PLAYERS_CACHE_S = 5.0


def _active_players() -> dict[str, str]:
    """Consulta na API os usernames públicos dos jogadores em sessão nos consoles deste agente (cache curto).
    Nunca grava identificadores em disco; se offline ou sem config, devolve {} sem bloquear o painel."""
    try:
        raw = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    url = str(raw.get('api_url') or '').strip().rstrip('/')
    token = str(raw.get('agent_token') or '').strip()
    if not url or not token or token.startswith('COLE_'):
        return {}
    parsed = urllib.parse.urlparse(url)
    if not (parsed.scheme == 'https' and parsed.hostname) and not (
            parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost')):
        return {}
    now = time.monotonic()
    token_digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    cache_key = (str(CONFIG), url, token_digest)
    with _players_lock:
        if _players_cache.get('key') == cache_key and now - _players_cache.get('at', 0.0) < PLAYERS_CACHE_S:
            return dict(_players_cache['players'])
    req = urllib.request.Request(f'{url}/agents/active-players', headers={'Authorization': f'Bearer {token}'})
    players: dict[str, str] = {}
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:  # noqa: S310 - url validada acima (https ou loopback)
            payload = json.loads(resp.read(65536).decode('utf-8', 'replace'))
        raw_players = payload.get('players') if isinstance(payload, dict) else None
        if isinstance(raw_players, dict):
            players = {str(k): str(v).strip() for k, v in raw_players.items() if k and isinstance(v, str) and v.strip()}
    except (OSError, ValueError, urllib.error.URLError):
        players = {}
    with _players_lock:
        _players_cache.update(key=cache_key, at=time.monotonic(), players=players)
    return dict(players)


def _com_memoria(rows: dict[str, dict]) -> dict[str, dict]:
    """Uma leitura do registro que falha ou chega atrasada (registro grande, agente sob carga) fazia o console sumir
    do painel e voltar. Guarda a última medição de cada console e a mantém por SESSION_GRACE_S depois de vista."""
    now = time.monotonic()
    out = dict(rows)
    with _vistos_lock:
        for key, row in rows.items():
            if row['age_s'] <= SESSION_RECENT_S:
                _vistos[key] = (now - row['age_s'], row)
        for key, (seen, row) in list(_vistos.items()):
            if now - seen > SESSION_GRACE_S:
                _vistos.pop(key, None)
            elif key not in out or out[key]['age_s'] > SESSION_RECENT_S:
                out[key] = {**row, 'age_s': min(now - seen, SESSION_RECENT_S)}
    return out


def session_state() -> dict:
    """Consoles com vídeo sendo enviado agora (medição de vídeo com até 25 s) e os cadastrados no agente."""
    rows = _com_memoria(logs.video_metrics_by_console(agent_log()))
    linked = linked_consoles()
    active_ids = [k for k, r in rows.items() if k and r['age_s'] <= SESSION_RECENT_S]
    players = _active_players() if active_ids else {}
    sessions = []
    for key, row in sorted(rows.items(), key=lambda kv: kv[1]['age_s']):
        if row['age_s'] > SESSION_RECENT_S:
            continue
        name = row.get('nome') or (_short(key) if key else 'Console sem identificação')
        data = dict(row['dados'])
        player_name = players.get(key) or (str(data['jogador']).strip() if data.get('jogador') else '')
        if player_name:
            data['jogador'] = player_name
        sessions.append({'id': key, 'nome': name, 'cadastrado': key in linked or name in linked, 'idade_s': round(row['age_s']),
                         'jogador': player_name or None, 'dados': data})
    newest = min((r['age_s'] for r in rows.values()), default=None)
    first = sessions[0] if sessions else None
    by_name = {x['nome']: x for x in sessions}
    menu = []
    for name in linked:
        live = by_name.pop(_short(name), None) or by_name.pop(name, None)
        menu.append(_menu_item(_short(name), True, live))
    menu.extend(_menu_item(x['nome'], False, x) for x in by_name.values())
    return {'ativa': bool(sessions), 'em_sessao': len(sessions), 'sessoes': sessions, 'consoles': menu,
            'vinculados': [{'nome': _short(n), 'completo': n} for n in linked], 'total_vinculados': len(linked),
            'medicao': {'age_s': first['idade_s'], 'dados': first['dados']} if first else None,
            'ultima_medicao_s': round(newest) if newest is not None else None}


def console_preview(name: str) -> tuple[int, bytes, str]:
    """Quadro atual de um console cadastrado, pedido ao agente local. Devolve (status, corpo, tipo de conteúdo).
    O token do agente só é lido aqui, no servidor do painel; nunca vai ao navegador."""
    # O agente identifica o console pelo id da API (o mesmo das linhas de vídeo), não pelo apelido do config.json.
    if not name or name not in {x['id'] for x in session_state()['sessoes'] if x['id']}:
        return 404, b'', 'text/plain'
    try:
        token = str(json.loads(CONFIG.read_text(encoding='utf-8-sig')).get('api_to_agent_token') or '')
    except (OSError, ValueError):
        token = ''
    if not token:
        return 503, b'', 'text/plain'
    req = urllib.request.Request(f'{AGENT_URL}v1/consoles/{urllib.parse.quote(name, safe="")}/preview.jpg',
                                 headers={'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return 200, resp.read(512 * 1024), 'image/jpeg'
    except urllib.error.HTTPError as e:
        return (404 if e.code == 404 else 502), b'', 'text/plain'
    except (OSError, ValueError):
        return 503, b'', 'text/plain'


_cpu_lock = threading.Lock()
_cpu_last: tuple[float, float] | None = None


def machine_cpu_pct() -> float:
    """Uso do processador da máquina desde a última consulta, em %. O psutil guarda a última amostra por thread e
    este servidor atende cada pedido numa thread nova (sempre 0 %): por isso a amostra fica aqui, compartilhada."""
    global _cpu_last
    def sample() -> tuple[float, float]:
        t = psutil.cpu_times()
        return sum(t), t.idle
    with _cpu_lock:
        prev = _cpu_last
        if prev is None:
            prev = sample()
            time.sleep(0.25)
        cur = _cpu_last = sample()
    total = cur[0] - prev[0]
    return round(max(0.0, min(100.0, (1 - (cur[1] - prev[1]) / total) * 100)), 1) if total > 0 else 0.0


def system_state() -> dict:
    vm = psutil.virtual_memory()
    return {'cpu_pct': machine_cpu_pct(), 'ram_pct': vm.percent,
            'ram_usada_gb': round((vm.total - vm.available) / 1073741824, 1), 'ram_total_gb': round(vm.total / 1073741824, 1)}


def used_services() -> tuple[str, ...]:
    """Serviços que existem neste PC. Um PC só de agente não tem API nem túnel: não são cobrados nem mostrados.
    Vale como "instalado" o segredo guardado pelo Configurar-Inicio-Automatico.ps1 ou o processo já em execução."""
    used = ['agente']
    for name, secret in (('api', 'db-password.dpapi'), ('tunel', 'tunnel-token.dpapi')):
        if (HOME / secret).exists() or find_processes(name):
            used.append(name)
    return tuple(used)


def agent_alert() -> dict | None:
    """Card 468: alerta persistente gravado pelo agente enquanto o vídeo estiver preso."""
    try:
        row = json.loads((HOME / 'agente-alerta.json').read_text(encoding='utf-8'))
        return {'nivel': 'erro', 'texto': f"{row['texto']} (desde {row['desde']})"}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def snapshot() -> dict:
    services = [service_state(s) for s in used_services()]
    sessao = session_state()
    problems = [s for s in services if s['estado'] != 'rodando']
    if not problems:
        summary = {'nivel': 'ok', 'texto': 'Tudo funcionando.'}
    elif any(s['id'] == 'api' and s['estado'] == 'parado' for s in problems):
        summary = {'nivel': 'erro', 'texto': 'A API está parada: o site está fora do ar.'}
    else:
        summary = {'nivel': 'aviso', 'texto': 'Atenção: ' + '; '.join(f"{s['nome']} {_LABEL[s['estado']]}" for s in problems) + '.'}
    summary = agent_alert() or summary
    return {'em': time.strftime('%H:%M:%S'), 'resumo': summary, 'servicos': services, 'sessao': sessao,
            'sistema': system_state(), 'ultima_acao': _last_action or None}


_LABEL = {'rodando': 'funcionando', 'parado': 'parado', 'sem_resposta': 'sem resposta', 'atencao': 'precisa de atenção'}


def _run_script(cmd: list[str], timeout: float):
    """Roda o script e devolve returncode/stdout/stderr.

    A saída vai para arquivos temporários, não para pipes: o script inicia serviços em segundo plano (túnel, API,
    agente) e esses filhos herdam os handles. Com pipe, subprocess.run esperaria o fim do filho (o EOF nunca chega)
    e a ação "Iniciar" estouraria o tempo mesmo com o serviço no ar."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        out.seek(0)
        err.seek(0)
        return types.SimpleNamespace(returncode=proc.returncode, stdout=out.read().decode('utf-8', 'replace'),
                                     stderr=err.read().decode('utf-8', 'replace'))


def run_action(service: str, action: str, force: bool = False) -> dict:
    """Executa iniciar/parar/reiniciar pelo script PowerShell. Uma ação por vez; avisa se há jogador em sessão."""
    if service not in SERVICES or action not in ACTIONS:
        return {'ok': False, 'mensagem': 'Ação desconhecida.'}
    if action != 'iniciar' and service in ('agente', 'api') and not force and session_state()['ativa']:
        return {'ok': False, 'sessao_ativa': True,
                'mensagem': 'Há um jogador em sessão agora. Parar ou reiniciar derruba a partida. Confirme para continuar mesmo assim.'}
    if not _action_lock.acquire(blocking=False):
        return {'ok': False, 'mensagem': 'Outra ação ainda está em andamento. Aguarde alguns segundos.'}
    try:
        started = time.time()
        try:
            done = _run_script(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(SCRIPT), '-Servico', service, '-Acao', action], 90)
            ok = done.returncode == 0
            message = (done.stdout.strip().splitlines() or [''])[-1] if ok else (done.stderr.strip().splitlines() or done.stdout.strip().splitlines() or ['Falhou sem mensagem.'])[-1]
        except subprocess.TimeoutExpired:
            ok, message = False, 'A ação demorou mais de 90 s e foi interrompida. Confira o estado antes de tentar de novo.'
        except OSError as e:
            ok, message = False, f'Não foi possível executar o script: {type(e).__name__}.'
        result = {'ok': ok, 'mensagem': logs.redact(message)[:300], 'servico': service, 'acao': action, 'duracao_s': round(time.time() - started, 1)}
        _invalidate_scan_cache()
        _last_action.clear()
        _last_action.update({**result, 'quando': time.strftime('%H:%M:%S')})
        return result
    finally:
        _action_lock.release()


def support_summary() -> str:
    snap = snapshot()
    lines = [f"Painel Time de Fora, {snap['em']}", snap['resumo']['texto']]
    for s in snap['servicos']:
        lines.append(f"- {s['nome']}: {_LABEL[s['estado']]}; CPU {s['cpu_pct']}%; memória {s['ram_mb']} MB; {s['detalhe']}")
    sist = snap['sistema']
    lines.append(f"- Computador: CPU {sist['cpu_pct']}%; memória {sist['ram_usada_gb']}/{sist['ram_total_gb']} GB")
    lines.append(f"- Consoles: {snap['sessao'].get('em_sessao', 0)} em sessão; {snap['sessao'].get('total_vinculados', 0)} cadastrados no agente")
    return logs.redact('\n'.join(lines))

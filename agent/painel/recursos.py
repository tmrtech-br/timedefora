"""O que ocupa memória e processador neste computador e pode ser fechado para dar folga ao agente.

Só trabalha quando o usuário clica em "Liberar memória e processador". Nunca encerra nada sozinho:
o painel lista, o usuário confirma, e cada pedido é revalidado aqui antes de encerrar.
"""
from __future__ import annotations

import os
import threading
import time

import psutil

from . import services

_lock = threading.Lock()
MIN_RAM_MB = 80.0
MIN_CPU_PCT = 1.0
MAX_ITEMS = 12

# Nunca listados nem encerrados: sistema, segurança, as peças do próprio Time de Fora e as ferramentas desta sessão.
PROTEGIDOS = {
    'system', 'system idle process', 'registry', 'memory compression', 'smss.exe', 'csrss.exe', 'wininit.exe', 'winlogon.exe',
    'services.exe', 'lsass.exe', 'svchost.exe', 'dwm.exe', 'explorer.exe', 'fontdrvhost.exe', 'sihost.exe', 'ctfmon.exe',
    'taskhostw.exe', 'runtimebroker.exe', 'searchhost.exe', 'searchindexer.exe', 'startmenuexperiencehost.exe',
    'shellexperiencehost.exe', 'textinputhost.exe', 'audiodg.exe', 'wudfhost.exe', 'spoolsv.exe', 'wmiprvse.exe',
    'conhost.exe', 'dllhost.exe', 'msmpeng.exe', 'nissrv.exe', 'securityhealthservice.exe', 'securityhealthsystray.exe',
    'cloudflared.exe', 'ffmpeg.exe', 'vmmem', 'vmmemwsl', 'wslservice.exe', 'wslhost.exe',
}
PROTEGIDOS_PREFIXO = ('python', 'pythonw', 'powershell', 'pwsh', 'cmd', 'chiaki', 'claude', 'cloudflared', 'windowsterminal', 'wt.')

SUGESTOES = (
    (('chrome', 'msedge', 'firefox', 'brave', 'opera', 'vivaldi'),
     'Navegador: feche as abas e janelas que não está usando. Se fechar todos, a janela do painel também fecha, mas nenhum serviço para.'),
    (('msedgewebview2',), 'Componente de janelas de outros aplicativos: fechar pode fechar esses aplicativos junto. Prefira fechar os próprios aplicativos.'),
    (('chrome-headless-shell', 'headless_shell'), 'Navegador automatizado sem janela (testes ou capturas de tela): pode ser encerrado se nenhum teste estiver rodando.'),
    (('teams', 'ms-teams', 'discord', 'slack', 'whatsapp', 'telegram', 'zoom'),
     'Aplicativo de conversa: pode ficar fechado enquanto os consoles estão em uso.'),
    (('spotify', 'itunes', 'vlc', 'wmplayer'), 'Player de mídia: feche se não estiver ouvindo.'),
    (('onedrive', 'dropbox', 'googledrive', 'googledrivefs'), 'Sincronização de arquivos: pode ser pausada durante as partidas.'),
    (('steam', 'epicgameslauncher', 'battle.net', 'origin', 'eadesktop', 'gog'), 'Loja de jogos: feche se não estiver jogando neste computador.'),
    (('code', 'devenv', 'idea64', 'pycharm64', 'node'),
     'Editor ou ferramenta de desenvolvimento: salve o trabalho antes. Fechar encerra também o que roda dentro dele (terminais e assistentes).'),
    (('obs64', 'obs', 'streamlabs'), 'Gravação ou transmissão de tela: pesa muito na placa de vídeo e no processador.'),
)


def _protegido(nome: str) -> bool:
    n = (nome or '').lower()
    return n in PROTEGIDOS or n.startswith(PROTEGIDOS_PREFIXO)


def _sugestao(nome: str) -> str:
    n = (nome or '').lower()
    n = n[:-4] if n.endswith('.exe') else n
    for chaves, texto in SUGESTOES:
        if n in chaves:
            return texto
    return 'Programa aberto neste computador: feche se não estiver usando.'


def _meu_usuario() -> str | None:
    try:
        return psutil.Process().username()
    except (psutil.Error, OSError):
        return None


def _pids_do_painel() -> set[int]:
    """Painel, quem o iniciou e os serviços (agente, API, túnel, vigia da API): nunca são oferecidos."""
    pids = {os.getpid()}
    try:
        pids.update(p.pid for p in psutil.Process().parents())
    except (psutil.Error, OSError):
        pass
    for lista in services._scan().values():
        for p in lista:
            pids.add(p.pid)
            try:
                pids.update(c.pid for c in p.children(recursive=True))
            except (psutil.Error, OSError):
                pass
    return pids


def _elegivel(p: psutil.Process, nome: str, usuario: str | None, excluidos: set[int]) -> bool:
    if p.pid in excluidos or p.pid <= 4 or _protegido(nome):
        return False
    try:
        return usuario is not None and p.username() == usuario
    except (psutil.Error, OSError):
        return False


def listar(espera: float = 0.8) -> dict:
    with _lock:  # uma amostragem por vez, mesmo com duas janelas abertas
        return _listar(espera)


def _listar(espera: float) -> dict:
    """Amostra de uso (RAM agora, CPU numa janela curta) agrupada por programa, dos que mais pesam para os que menos."""
    usuario = _meu_usuario()
    excluidos = _pids_do_painel()
    procs = []
    for p in psutil.process_iter(['name']):
        try:
            nome = p.info['name'] or ''
            if _elegivel(p, nome, usuario, excluidos):
                p.cpu_percent(interval=None)
                procs.append((p, nome))
        except (psutil.Error, OSError):
            continue
    time.sleep(espera)
    cores = psutil.cpu_count() or 1
    grupos: dict[str, dict] = {}
    for p, nome in procs:
        try:
            cpu = p.cpu_percent(interval=None) / cores
            ram = p.memory_info().rss / 1048576
            criado = p.create_time()
        except (psutil.Error, OSError):
            continue
        g = grupos.setdefault(nome.lower(), {'nome': nome, 'ram_mb': 0.0, 'cpu_pct': 0.0, 'processos': []})
        g['ram_mb'] += ram
        g['cpu_pct'] += cpu
        g['processos'].append({'pid': p.pid, 'criado': criado})
    itens = [g for g in grupos.values() if g['ram_mb'] >= MIN_RAM_MB or g['cpu_pct'] >= MIN_CPU_PCT]
    itens.sort(key=lambda g: (g['ram_mb'] / 512.0) + g['cpu_pct'], reverse=True)
    itens = itens[:MAX_ITEMS]
    for g in itens:
        g['ram_mb'] = round(g['ram_mb'])
        g['cpu_pct'] = round(g['cpu_pct'], 1)
        g['quantidade'] = len(g['processos'])
        g['sugestao'] = _sugestao(g['nome'])
    vm = psutil.virtual_memory()
    return {
        'itens': itens,
        'livre_gb': round(vm.available / 1073741824, 1), 'total_gb': round(vm.total / 1073741824, 1),
        'liberavel_mb': sum(g['ram_mb'] for g in itens), 'liberavel_cpu_pct': round(sum(g['cpu_pct'] for g in itens), 1),
    }


def encerrar(processos: list[dict]) -> dict:
    """Encerra, com pedido educado (terminate), só os processos confirmados e que ainda são os mesmos da lista."""
    usuario = _meu_usuario()
    excluidos = _pids_do_painel()
    fechados = recusados = 0
    alvos = []
    for item in processos[:60]:
        try:
            pid, criado = int(item['pid']), float(item['criado'])
            p = psutil.Process(pid)
            nome = p.name()
            if abs(p.create_time() - criado) > 1 or not _elegivel(p, nome, usuario, excluidos):
                recusados += 1
                continue
            p.terminate()
            alvos.append(p)
        except (KeyError, TypeError, ValueError, psutil.Error, OSError):
            recusados += 1
    gone, alive = psutil.wait_procs(alvos, timeout=3)
    fechados = len(gone)
    recusados += len(alive)
    texto = f'{fechados} processo(s) encerrado(s).' if not recusados else f'{fechados} encerrado(s); {recusados} não puderam ser encerrados.'
    return {'ok': fechados > 0 or not processos, 'fechados': fechados, 'recusados': recusados, 'mensagem': texto}

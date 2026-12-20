"""Servidor local do painel (127.0.0.1). Só responde a quem tem o cookie do painel; não abre CORS."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import banco, csrf, instalacao, logs, recursos, services

STATIC = Path(__file__).with_name('static')
ASSETS = Path(__file__).with_name('assets')
COOKIE = 'painel'
MAX_BODY = 4096
REJECT_DRAIN_LIMIT = 65536
REJECT_DRAIN_SECONDS = 0.2
_verify_lock = threading.Lock()
_CSRF_PREFIXES = ('/api/testes/', '/api/git/', '/api/backup/')


class PainelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        port: int,
        token: str | None = None,
        *,
        test_supervisor=None,
        git_flow=None,
        backup_service=None,
    ):
        super().__init__(('127.0.0.1', port), Handler)
        self.token = token or secrets.token_urlsafe(32)
        self.port = self.server_address[1]
        self.hosts = {f'127.0.0.1:{self.port}', f'localhost:{self.port}'}
        self._svc_lock = threading.Lock()
        self._test_supervisor = test_supervisor
        self._git_flow = git_flow
        self._backup_service = backup_service

    def get_test_supervisor(self):
        with self._svc_lock:
            if self._test_supervisor is None:
                from .test_supervisor import TestSupervisor
                sup = TestSupervisor()
                sup.recover_stale_run()
                self._test_supervisor = sup
            return self._test_supervisor

    def get_git_flow(self):
        with self._svc_lock:
            if self._git_flow is None:
                from .git_flow import GitFlowService
                sup = self._test_supervisor
                if sup is None:
                    from .test_supervisor import TestSupervisor
                    sup = TestSupervisor()
                    sup.recover_stale_run()
                    self._test_supervisor = sup
                self._git_flow = GitFlowService(supervisor=sup)
            return self._git_flow

    def get_backup_service(self):
        with self._svc_lock:
            if self._backup_service is None:
                from .backup_service import BackupService
                from .test_supervisor import check_trusted_game_session
                checker = (self._test_supervisor.check_guard
                           if self._test_supervisor is not None
                           else check_trusted_game_session)
                self._backup_service = BackupService(session_checker=checker)
            return self._backup_service


class Handler(BaseHTTPRequestHandler):
    server: PainelServer
    server_version = 'PainelTimeDeFora'
    sys_version = ''

    def log_message(self, fmt, *args):  # sem registro por requisição: o painel não deve gerar escrita em disco
        return

    # -- segurança -----------------------------------------------------------------------------------
    def _host_ok(self) -> bool:
        return (self.headers.get('Host') or '').lower() in self.server.hosts

    def _origin_ok(self) -> bool:
        origin = self.headers.get('Origin')
        return origin is None or origin.lower() in {f'http://{h}' for h in self.server.hosts}

    def _cookie_ok(self) -> bool:
        for part in (self.headers.get('Cookie') or '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == COOKIE and hmac.compare_digest(value, self.server.token):
                return True
        return False

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data):
        self._send(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def _deny(self):
        self._send(403, 'Acesso negado.'.encode('utf-8'), 'text/plain; charset=utf-8')

    def _drain_rejected_body(self):
        """Consome apenas bytes limitados antes de recusar; nunca espera corpo arbitrário."""
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            return
        remaining = min(max(length, 0), REJECT_DRAIN_LIMIT)
        if not remaining:
            return
        deadline = time.monotonic() + REJECT_DRAIN_SECONDS
        previous = self.connection.gettimeout()
        try:
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, socket.timeout):
            pass
        finally:
            self.connection.settimeout(previous)

    # -- rotas ---------------------------------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._deny()
        url = urlparse(self.path)
        if url.path == '/':
            token = (parse_qs(url.query).get('t') or [''])[0]
            if token and hmac.compare_digest(token, self.server.token):
                return self._send(302, b'', 'text/plain', {
                    'Location': '/', 'Set-Cookie': f'{COOKIE}={self.server.token}; Path=/; HttpOnly; SameSite=Strict'})
            if not self._cookie_ok():
                return self._send(401, 'Abra o painel pelo atalho "Painel Time de Fora".'.encode('utf-8'), 'text/plain; charset=utf-8')
            return self._send(200, (STATIC / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        if not self._cookie_ok():
            return self._deny()
        if url.path == '/favicon.ico':
            ico = ASSETS / 'painel.ico'
            if ico.is_file():
                return self._send(200, ico.read_bytes(), 'image/x-icon')
            svg = ASSETS / 'logo.svg'
            if svg.is_file():
                return self._send(200, svg.read_bytes(), 'image/svg+xml; charset=utf-8')
            return self._send(404, b'', 'text/plain')
        if url.path == '/logo.svg':
            svg = ASSETS / 'logo.svg'
            if svg.is_file():
                return self._send(200, svg.read_bytes(), 'image/svg+xml; charset=utf-8')
            return self._send(404, b'', 'text/plain')
        query = parse_qs(url.query)
        if url.path == '/api/estado':
            return self._json(200, services.snapshot())
        if url.path == '/api/log':
            return self._log(query)
        if url.path == '/api/banco':
            return self._json(200, banco.consultar())
        if url.path == '/api/recursos':
            return self._json(200, recursos.listar())
        if url.path == '/api/resumo':
            return self._json(200, {'texto': services.support_summary()})
        if url.path == '/api/instalacao':
            return self._json(200, self._instalacao(bool((query.get('chiaki') or [''])[0] == '1')))
        if url.path == '/api/instalacao/job':
            return self._json(200, instalacao.JOB.snapshot())
        if url.path == '/api/quadro':
            status, body, ctype = services.console_preview((query.get('console') or [''])[0])
            return self._send(status, body, ctype)
        if url.path == '/api/agentes':
            return self._json(200, instalacao.agentes(instalacao.default_ctx()))
        if url.path == '/api/worktrees':
            return self._json(200, self.server.get_git_flow().list_worktrees())
        if url.path == '/api/testes':
            sup = self.server.get_test_supervisor()
            verificacao = None
            worktree_erro = ''
            wt = (query.get('worktree') or [''])[0].strip()
            if (query.get('verificar') or [''])[0] == '1':
                verificacao = sup.check_guard()
                if wt:
                    try:
                        sup._validate_wt(wt)
                    except ValueError as exc:
                        worktree_erro = str(exc)
            snap = sup.snapshot()
            if verificacao is not None:
                snap['verificacao'] = verificacao
            if worktree_erro:
                snap['worktree_erro'] = worktree_erro
            return self._json(200, snap)
        if url.path == '/api/git':
            wt = (query.get('worktree') or [''])[0] or None
            return self._json(200, self.server.get_git_flow().inspect(wt))
        if url.path == '/api/actions':
            wt = (query.get('worktree') or [''])[0] or None
            return self._json(200, self.server.get_git_flow().actions_status(wt))
        if url.path == '/api/backup/historico':
            return self._json(200, self.server.get_backup_service().history())
        if url.path == '/api/backup/estado':
            return self._json(200, self.server.get_backup_service().status())
        self._send(404, b'', 'text/plain')

    def _instalacao(self, chiaki: bool) -> dict:
        ctx = instalacao.default_ctx()
        ctx.usa_chiaki = chiaki
        with _verify_lock:  # a verificação roda programas do sistema: uma por vez
            resultados = instalacao.verificar(ctx)
        return {'pc': instalacao.pc_info(ctx), 'resultados': resultados, 'plano': instalacao.plano(resultados),
                'agente_rodando': bool(services.find_processes('agente')), 'job': instalacao.JOB.snapshot()}

    def _log(self, query):
        service = (query.get('servico') or [''])[0]
        if service not in services.SERVICES:
            return self._json(400, {'erro': 'Serviço inválido.'})
        path = services.log_file(service)
        if path is None:
            return self._json(200, {'arquivo': None, 'linhas': [], 'posicao': 0,
                                    'aviso': 'Ainda não há registro em arquivo para este serviço.'})
        try:
            offset = int((query.get('desde') or ['0'])[0])
        except ValueError:
            offset = 0
        text, size = logs.read_since(path, offset)
        return self._json(200, {'arquivo': path.name, 'linhas': logs.to_entries(text), 'posicao': size, 'reinicio': offset == 0 or offset > size})

    def do_POST(self):
        path = urlparse(self.path).path
        if not (self._host_ok() and self._cookie_ok()):
            self._drain_rejected_body()
            return self._deny()
        if path.startswith(_CSRF_PREFIXES):
            if not csrf.valid_mutation(self.headers, self.server.hosts):
                self._drain_rejected_body()
                return self._deny()
        elif not self._origin_ok():
            self._drain_rejected_body()
            return self._deny()
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            self._drain_rejected_body()
            return self._json(413, {'erro': 'Pedido grande demais.'})
        if length < 0:
            return self._json(400, {'erro': 'Pedido inválido.'})
        try:
            body = json.loads(self.rfile.read(length) or b'{}')
        except ValueError:
            return self._json(400, {'erro': 'Pedido inválido.'})
        if not isinstance(body, dict):
            return self._json(400, {'erro': 'Pedido inválido.'})
        if path == '/api/acao':
            result = services.run_action(str(body.get('servico', '')), str(body.get('acao', '')), bool(body.get('forcar')))
            return self._json(200, result)
        if path == '/api/banco/liberar':
            return self._json(200, banco.liberar(body.get('minutos')))
        if path == '/api/encerrar':
            itens = body.get('processos')
            if not isinstance(itens, list) or not itens:
                return self._json(400, {'erro': 'Nada para encerrar.'})
            return self._json(200, recursos.encerrar([i for i in itens if isinstance(i, dict)]))
        if path == '/api/instalacao/executar':
            ids = instalacao.validar_ids(body.get('passos'))
            if ids is None:
                return self._json(400, {'erro': 'Plano inválido.'})
            if services.find_processes('agente') and not body.get('permitir'):
                return self._json(409, {'erro': 'O agente já roda neste PC. Confirme "Permitir alterar este PC" para continuar.'})
            ctx = instalacao.default_ctx()
            ctx.usa_chiaki = bool(body.get('chiaki'))
            ok, mensagem = instalacao.JOB.start(ctx, ids)
            return self._json(200 if ok else 409, {'ok': ok, 'mensagem': mensagem})
        if path == '/api/instalacao/tokens':
            return self._json(200, instalacao.salvar_tokens(instalacao.default_ctx(), str(body.get('api_url', '')),
                                                           str(body.get('agent_token', '')), str(body.get('api_to_agent_token', ''))))
        if path == '/api/abrir-pasta':
            try:
                os.startfile(str(services.LOGS_DIR))  # type: ignore[attr-defined]
            except (AttributeError, OSError):
                return self._json(200, {'ok': False, 'mensagem': 'Não foi possível abrir a pasta.'})
            return self._json(200, {'ok': True})
        if path == '/api/testes/iniciar':
            wt = body.get('worktree')
            wt_str = str(wt) if isinstance(wt, str) and wt.strip() else None
            return self._json(200, self.server.get_test_supervisor().start(worktree=wt_str))
        if path == '/api/testes/pausar':
            return self._json(200, self.server.get_test_supervisor().pause())
        if path == '/api/testes/retomar':
            return self._json(200, self.server.get_test_supervisor().resume())
        if path == '/api/testes/parar':
            return self._json(200, self.server.get_test_supervisor().stop())
        if path == '/api/git/branch':
            wt = body.get('worktree')
            wt_str = str(wt) if isinstance(wt, str) and wt.strip() else None
            return self._json(200, self.server.get_git_flow().create_branch(wt_str, str(body.get('branch', ''))))
        if path == '/api/git/push':
            wt = body.get('worktree')
            wt_str = str(wt) if isinstance(wt, str) and wt.strip() else None
            return self._json(200, self.server.get_git_flow().push_branch(wt_str))
        if path == '/api/git/pr':
            wt = body.get('worktree')
            wt_str = str(wt) if isinstance(wt, str) and wt.strip() else None
            return self._json(200, self.server.get_git_flow().open_pr(
                wt_str,
                title=str(body.get('titulo', '')),
                body=str(body.get('descricao', '')),
                urgent=bool(body.get('urgente')),
                confirm_urgent=bool(body.get('confirmar_urgente')),
                urgent_reason=str(body.get('motivo_urgente', '')),
            ))
        if path in ('/api/backup/criar', '/api/backup/verificar', '/api/backup/conferir', '/api/backup/restaurar'):
            bs = self.server.get_backup_service()
            pwd = body.get('senha')
            pwd_str = pwd if isinstance(pwd, str) else ''
            try:
                if path == '/api/backup/criar':
                    res = bs.save(str(body.get('destino', '')), str(body.get('raiz', '')),
                                  pwd_str, str(body.get('modo', 'sistema')))
                elif path == '/api/backup/verificar':
                    res = bs.verify(str(body.get('arquivo', '')), str(body.get('raiz', '')),
                                    pwd_str, str(body.get('modo', 'sistema')))
                elif path == '/api/backup/conferir':
                    res = bs.preview_restore(str(body.get('arquivo', '')), str(body.get('raiz', '')),
                                             pwd_str, str(body.get('modo', 'sistema')))
                else:
                    res = bs.restore(
                        str(body.get('arquivo', '')), str(body.get('raiz', '')),
                        pwd_str, str(body.get('modo', 'sistema')),
                        confirmed=bool(body.get('confirmado')),
                        plan_id=str(body.get('plano_id', '')),
                        overwrite_newer_secrets=bool(body.get('sobrescrever_segredos')),
                        confirm_start_services=bool(body.get('confirmar_iniciar_servicos')),
                        confirm_check_api=bool(body.get('confirmar_consultar_api')),
                    )
            finally:
                body['senha'] = ''
                pwd_str = ''
            return self._json(200, res)
        self._send(404, b'', 'text/plain')


def open_window(url: str) -> None:
    """Abre o painel como janela própria (Edge/Chrome em modo aplicativo); sem navegador, usa o padrão."""
    candidates = [Path(os.environ.get(v, '')) / sub for v in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')
                  for sub in ('Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe')]
    for exe in candidates:
        if exe.is_file():
            subprocess.Popen([str(exe), f'--app={url}', '--start-maximized'], close_fds=True)
            return
    import webbrowser
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='painel', description='Painel do Time de Fora')
    ap.add_argument('--porta', type=int, default=8770)
    ap.add_argument('--abrir', action='store_true', help='abre a janela do painel ao iniciar')
    args = ap.parse_args(argv)
    url_file = services.HOME / 'painel.url'
    try:
        server = PainelServer(args.porta)
    except OSError:
        # Já existe um painel rodando: só abre a janela dele.
        if args.abrir and url_file.exists():
            open_window(url_file.read_text(encoding='utf-8').strip())
            return 0
        print('Porta do painel em uso.', file=sys.stderr)
        return 1
    url = f'http://127.0.0.1:{server.port}/?t={server.token}'
    services.HOME.mkdir(parents=True, exist_ok=True)
    url_file.write_text(url, encoding='utf-8')
    if args.abrir:
        open_window(url)
    try:
        server.serve_forever(poll_interval=1.0)
    finally:
        try:
            url_file.unlink()
        except OSError:
            pass
    return 0

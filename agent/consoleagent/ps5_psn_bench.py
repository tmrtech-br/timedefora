# SPDX-License-Identifier: AGPL-3.0-only
"""Bancada isolada MEL-0068. Nunca iniciar servidor, jogos ou presença."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time

from .config import load
from .runtime import target_from


STAGES = {
    'device_validated': 'dispositivo', 'session_created': 'sessão', 'console_join': 'ingresso',
    'control_ack': 'oferta de controle', 'control_udp': 'candidatos de controle',
    'control_accept': 'candidatos aceitos', 'control_rudp': 'RUDP',
    'remote_registration': 'registro', 'remote_session_init': 'inicialização',
    'control_authenticated': 'autenticação', 'media_udp': 'candidatos de mídia',
    'media_video': 'vídeo', 'media_audio': 'áudio',
}


class Report:
    def __init__(self):
        self.seen = set()
        self.last = 'configuração'

    def __call__(self, stage, message='', identifier=None):
        if stage in STAGES and stage not in self.seen:
            self.last = STAGES[stage]
            self.seen.add(stage)
            print(f'OK: {self.last}', flush=True)


def bench_target(cfg, console):
    if cfg.ps5_psn_native_enabled is not True:
        raise ValueError('Chave local desabilitada.')
    t = target_from(cfg, console, {'target': {'route': 'internet_psn', 'platform_code': 'PS5'}})
    from remoteplay.psn.native import validate_target
    validate_target(t)
    return t


async def reversible_button(controller, *, hold=.12):
    try:
        controller.button('PS', 'press')
        await asyncio.sleep(hold)
    finally:
        controller.button('PS', 'release')


async def confirm(message, timeout=60):
    """Entrada limitada sem thread bloqueada sobrevivendo a cancelamento."""
    print(message + ' [s/n]', flush=True)
    async with asyncio.timeout(timeout):
        while True:
            if sys.platform == 'win32':
                import msvcrt
                if msvcrt.kbhit():
                    char = msvcrt.getwch().lower()
                    if char == '\x03':
                        raise KeyboardInterrupt
                    if char in ('s', 'n'):
                        return char == 's'
            else:
                import select
                if select.select([sys.stdin], [], [], 0)[0]:
                    return sys.stdin.readline().strip().lower() == 's'
            await asyncio.sleep(.05)


def _check_live(session, receiver):
    from .links import DirectLink
    if (session.is_stopped or not receiver.last_video_at
            or time.monotonic() - receiver.last_video_at > DirectLink.CONTROL_VIDEO_MAX_AGE):
        raise ConnectionError('Queda de conexão ou vídeo sem quadro recente na bancada PSN.')


async def _ask_live(ask, message, session, receiver):
    """Interrompe a confirmação se a conexão cair; não envia o segundo toque às cegas."""
    _check_live(session, receiver)
    reply = asyncio.create_task(ask(message))
    try:
        while not reply.done():
            _check_live(session, receiver)
            await asyncio.wait((reply,), timeout=.1)
        _check_live(session, receiver)
        return reply.result()
    finally:
        reply.cancel()
        await asyncio.gather(reply, return_exceptions=True)


async def run(cfg, target, report, *, timeout=90, ask=confirm):
    import httpx
    from pyremoteplay.controller import Controller
    from remoteplay.psn.accounts import DEFAULT_PATH, shared_store
    from remoteplay.psn.native import open_authorized_connection
    from .links import _make_receiver, _rp

    if cfg.ps5_psn_native_enabled is not True:
        raise ValueError('Chave local desabilitada.')
    # Nenhuma consulta ao cofre antes de conferir chave, destino e prontidão do operador.
    from remoteplay.psn.native import validate_target
    validate_target(target)
    if not await ask('PS5 de bancada em outra rede, observado localmente, na tela inicial; '
                     'autoriza dois toques curtos em PS para abrir e fechar a central de controle?'):
        return False
    _, _, receiver_type = _rp()
    receiver = _make_receiver(receiver_type)
    controller = None
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(follow_redirects=False) as client:
                async with open_authorized_connection(client, shared_store(DEFAULT_PATH), target, receiver,
                                                       report, enabled=True) as session:
                    controller = Controller(session)
                    controller.start()
                    try:
                        # Efeito físico exige observação independente; envio não comprova controle.
                        _check_live(session, receiver)
                        await reversible_button(controller)
                        opened = await _ask_live(ask, 'A central abriu no PS5 correto?', session, receiver)
                        await reversible_button(controller)
                        restored = await _ask_live(ask, 'A tela inicial foi restaurada e vídeo/áudio estão corretos?',
                                                   session, receiver)
                        if opened and restored:
                            print('OK: controle observado e restaurado', flush=True)
                            return True
                        print('INCONCLUSIVO: controle não confirmado', flush=True)
                        return False
                    finally:
                        controller.stop()
                        controller = None
    finally:
        if controller is not None:
            controller.stop()
        receiver.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Protótipo PS5 PSN isolado; sem jogos, backend ou presença.')
    parser.add_argument('--config', required=True, help='Arquivo local existente do agente')
    parser.add_argument('--console', required=True, help='Chave local em consoles')
    parser.add_argument('--timeout', type=int, default=90, choices=range(20, 301), metavar='20..300')
    args = parser.parse_args(argv)
    # Executável isolado: bibliotecas não podem imprimir payloads, IPs ou exceções com segredos.
    logging.disable(logging.CRITICAL)
    report = Report()
    try:
        cfg = load(args.config)
        target = bench_target(cfg, args.console)
        ok = asyncio.run(run(cfg, target, report, timeout=args.timeout))
        print('RESULTADO: ' + ('etapas confirmadas; protótipo' if ok else 'inconclusivo'), flush=True)
        return 0 if ok else 2
    except (KeyboardInterrupt, asyncio.CancelledError):
        print('CANCELADO: encerramento solicitado', flush=True)
        return 130
    except Exception:
        # Não renderizar exceção, traceback, argumentos ou identificadores do config.
        print(f'FALHA: após {report.last}; confira configuração/rede/console', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

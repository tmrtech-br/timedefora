"""Rotina idempotente de saneamento de incidentes antigos `agent_offline` (Card 551).

Uso:
  python backend/scripts/close_stale_agent_offline_incidents.py                     # --dry-run (padrão; somente leitura)
  python backend/scripts/close_stale_agent_offline_incidents.py --apply             # aplica em transação única (somente com ok do dono)
  python backend/scripts/close_stale_agent_offline_incidents.py --include-retired   # inclui consoles arquivados/desativados
  python backend/scripts/close_stale_agent_offline_incidents.py --json              # resumo estruturado em JSON

Garantias:
- Nunca apaga histórico: fecha com `resolved_at`, `compensation='none'` e nota em `compensation_notes` + `audit_logs`.
- Nunca encerra incidentes vinculados a reserva (`reservation_id IS NOT NULL`) nem incidentes de outros tipos.
- Em `--dry-run`, abre a conexão em modo somente leitura (`conn.read_only = True`), com zero escritas.
- Em `--apply`, usa `FOR UPDATE OF i SKIP LOCKED` em transação única e é totalmente idempotente.
- Nunca imprime DSN, senhas ou credenciais.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core import timeutil  # noqa: E402
from app.services.agent_incidents import close_stale_agent_offline_incidents  # noqa: E402


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('deve ser um número inteiro >= 0') from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError('deve ser >= 0')
    return parsed


def run_cleanup(
    dsn: str,
    *,
    apply: bool = False,
    include_retired: bool = False,
    older_than_minutes: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Executa o saneamento em modo `--dry-run` (somente leitura) ou `--apply` (transação única)."""
    if not (dsn or '').strip():
        raise ValueError('DSN do PostgreSQL não informado (passe --dsn ou defina DATABASE_URL).')
    if older_than_minutes < 0:
        raise ValueError('older_than_minutes deve ser >= 0.')
    resolved_now = now or timeutil.now()
    older_than = timedelta(minutes=older_than_minutes) if older_than_minutes > 0 else None

    with psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None) as conn:
        if not apply:
            conn.read_only = True
            with conn.transaction():
                conn.execute("set local statement_timeout = '15s'")
                conn.execute("set local idle_in_transaction_session_timeout = '30s'")
                return close_stale_agent_offline_incidents(
                    conn,
                    now=resolved_now,
                    apply=False,
                    include_retired=include_retired,
                    older_than=older_than,
                )
        with conn.transaction():
            conn.execute("set local statement_timeout = '15s'")
            conn.execute("set local lock_timeout = '2s'")
            conn.execute("set local idle_in_transaction_session_timeout = '30s'")
            return close_stale_agent_offline_incidents(
                conn,
                now=resolved_now,
                apply=True,
                include_retired=include_retired,
                older_than=older_than,
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Encerra com nota incidentes antigos abertos de agent_offline cujo agente voltou (--dry-run é o padrão).'
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', default=True, help='Simula sem gravar no banco (padrão).')
    mode.add_argument('--apply', action='store_true', help='Aplica o encerramento em uma única transação.')
    parser.add_argument(
        '--include-retired',
        action='store_true',
        default=False,
        help='Também encerra incidentes agent_offline sem reserva de consoles arquivados/desativados.',
    )
    parser.add_argument(
        '--older-than-minutes',
        type=_non_negative_int,
        default=0,
        help='Encerra apenas incidentes abertos há pelo menos N minutos (padrão: 0).',
    )
    parser.add_argument('--dsn', default='', help='DSN PostgreSQL (padrão: variável de ambiente DATABASE_URL).')
    parser.add_argument('--json', action='store_true', help='Imprime saída estruturada em JSON.')
    args = parser.parse_args(argv)

    dsn = args.dsn or os.getenv('DATABASE_URL', '')
    if not dsn:
        print('Erro: informe --dsn ou defina DATABASE_URL.', file=sys.stderr)
        return 2

    try:
        summary = run_cleanup(
            dsn,
            apply=bool(args.apply),
            include_retired=bool(args.include_retired),
            older_than_minutes=int(args.older_than_minutes),
        )
    except Exception as exc:  # noqa: BLE001 - nunca expor DSN ou senha no traceback/erro
        print(f'Erro ao executar saneamento ({type(exc).__name__}).', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        tag = 'DRY-RUN (sem alterações no banco)' if summary['dry_run'] else 'APLICADO'
        print(
            f"[{tag}] verificados={summary['checked']} "
            f"elegiveis={summary['eligible']} "
            f"encerrados={summary['closed']} "
            f"ignorados={summary['skipped']} "
            f"travados_ignorados={summary['locked_skipped']} "
            f"timeout_s={summary['timeout_seconds']}"
        )
        for item in summary['items']:
            print(' [ELEGIVEL]', json.dumps(item, ensure_ascii=False))
        for item in summary['skipped_items']:
            print(' [IGNORADO]', json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

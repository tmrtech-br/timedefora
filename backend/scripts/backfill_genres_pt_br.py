"""Backfill idempotente de gêneros em inglês para pt-BR nas tabelas `genres`, `game_genres` e `owner_game_revisions`.

Uso:
  python backend/scripts/backfill_genres_pt_br.py              # --dry-run (padrão; somente leitura, zero escritas)
  python backend/scripts/backfill_genres_pt_br.py --apply      # aplica em transação única (somente com ordem do dono)
  python backend/scripts/backfill_genres_pt_br.py --json       # imprime resumo estruturado em JSON

Garantias:
- Usa o mesmo dicionário fixo pt-BR (`title_catalog.translate_genre_pt_br`) da importação.
- Preserva a convenção atual de `genres.slug` (`re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'genero'`),
  sem alterar schema nem função de slug.
- Faz MERGE seguro quando o gênero pt-BR destino já existe (ou quando múltiplos sinônimos em inglês
  convergem para o mesmo gênero pt-BR), migrando `game_genres` sem duplicatas e removendo órfãos.
- Atualiza `before_data['genres']` e `after_data['genres']` (ordenados) apenas em `owner_game_revisions`
  com `status = 'pending'`, preservando a invariante de aprovação de `admin.py` (`_owner_game_snapshot == before_data`).
- Idempotente: executar novamente após `--apply` não realiza alterações.
- Nunca imprime DSN, senhas ou credenciais.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.title_catalog import translate_genre_pt_br  # noqa: E402


def genre_slug(name: str) -> str:
    """Mesma convenção de slug de `admin._set_game_relations` e `psapp_inventory.register_installed_game`."""
    return re.sub(r'[^a-z0-9]+', '-', (name or '').strip().lower()).strip('-') or 'genero'


def _translate_genre_list(values: Any) -> list[str] | None:
    if not isinstance(values, list):
        return None
    translated = sorted({
        translate_genre_pt_br(str(v))
        for v in values
        if isinstance(v, str) and v.strip() and translate_genre_pt_br(str(v))
    })
    return translated


def _find_target_genre(
    genres_by_id: dict[str, dict[str, Any]],
    source_id: str,
    target_name: str,
    target_slug: str,
) -> dict[str, Any] | None:
    target_lower = target_name.strip().lower()
    # Prioriza match exato por nome (case-insensitive)
    for gid, row in genres_by_id.items():
        if gid == source_id:
            continue
        if str(row['name']).strip().lower() == target_lower:
            return row
    # Depois verifica se o slug destino já pertence a outro gênero com mesmo nome normalizado
    for gid, row in genres_by_id.items():
        if gid == source_id:
            continue
        if row['slug'] == target_slug and translate_genre_pt_br(row['name']).strip().lower() == target_lower:
            return row
    return None


def _pick_free_slug(genres_by_id: dict[str, dict[str, Any]], source_id: str, desired_slug: str) -> str:
    taken = {row['slug'] for gid, row in genres_by_id.items() if gid != source_id}
    if desired_slug not in taken:
        return desired_slug
    for idx in range(2, 10_000):
        candidate = f'{desired_slug}-{idx}'
        if candidate not in taken:
            return candidate
    return desired_slug


def _plan_and_apply(conn: psycopg.Connection, *, apply: bool) -> dict[str, Any]:
    rows = conn.execute('select id::text as id, slug, name from genres order by created_at, id').fetchall()
    genres_by_id: dict[str, dict[str, Any]] = {r['id']: dict(r) for r in rows}

    # Carrega contagem/links atuais apenas para cálculo preciso em dry-run (sem escritas).
    links_by_genre: dict[str, set[str]] = {}
    for link in conn.execute('select game_id::text as game_id, genre_id::text as genre_id from game_genres').fetchall():
        links_by_genre.setdefault(link['genre_id'], set()).add(link['game_id'])

    genres_renamed = 0
    genres_merged = 0
    links_migrated = 0
    actions: list[dict[str, Any]] = []

    for row in rows:
        source_id = row['id']
        if source_id not in genres_by_id:
            continue
        source_name = str(genres_by_id[source_id]['name'])
        target_name = translate_genre_pt_br(source_name)
        if not target_name or target_name == source_name:
            continue

        desired_slug = genre_slug(target_name)
        existing_target = _find_target_genre(genres_by_id, source_id, target_name, desired_slug)
        if existing_target is not None:
            target_id = existing_target['id']
            src_games = links_by_genre.get(source_id, set())
            dst_games = links_by_genre.setdefault(target_id, set())
            moved_count = len(src_games - dst_games)
            if apply:
                conn.execute(
                    '''insert into game_genres(game_id, genre_id)
                       select game_id, %s::uuid from game_genres where genre_id = %s::uuid
                       on conflict (game_id, genre_id) do nothing''',
                    (target_id, source_id),
                )
                conn.execute('delete from game_genres where genre_id = %s::uuid', (source_id,))
                conn.execute('delete from genres where id = %s::uuid', (source_id,))
            dst_games.update(src_games)
            links_by_genre.pop(source_id, None)
            genres_by_id.pop(source_id, None)
            genres_merged += 1
            links_migrated += moved_count
            actions.append({
                'action': 'merge',
                'from_name': source_name,
                'to_name': existing_target['name'],
                'links_migrated': moved_count,
            })
        else:
            new_slug = _pick_free_slug(genres_by_id, source_id, desired_slug)
            if apply:
                conn.execute(
                    'update genres set name = %s, slug = %s, updated_at = now() where id = %s::uuid',
                    (target_name, new_slug, source_id),
                )
            genres_by_id[source_id]['name'] = target_name
            genres_by_id[source_id]['slug'] = new_slug
            genres_renamed += 1
            actions.append({
                'action': 'rename',
                'from_name': source_name,
                'to_name': target_name,
                'slug': new_slug,
            })

    # Revisões pendentes de proprietários: preserva invariante `_owner_game_snapshot == before_data` (admin.py:350)
    revisions_updated = 0
    pending_revs = conn.execute(
        """select id::text as id, game_id::text as game_id, before_data, after_data
           from owner_game_revisions
           where status = 'pending'
           order by submitted_at, id"""
    ).fetchall()
    for rev in pending_revs:
        before_data = dict(rev['before_data']) if isinstance(rev['before_data'], dict) else {}
        after_data = dict(rev['after_data']) if isinstance(rev['after_data'], dict) else {}
        new_before_genres = _translate_genre_list(before_data.get('genres'))
        new_after_genres = _translate_genre_list(after_data.get('genres'))

        before_changed = new_before_genres is not None and new_before_genres != before_data.get('genres')
        after_changed = new_after_genres is not None and new_after_genres != after_data.get('genres')
        if not before_changed and not after_changed:
            continue

        if before_changed:
            before_data['genres'] = new_before_genres
        if after_changed:
            after_data['genres'] = new_after_genres

        if apply:
            conn.execute(
                'update owner_game_revisions set before_data = %s, after_data = %s where id = %s::uuid',
                (Jsonb(before_data), Jsonb(after_data), rev['id']),
            )
        revisions_updated += 1
        actions.append({
            'action': 'update_pending_revision',
            'game_id': rev['game_id'],
            'before_genres': before_data.get('genres'),
            'after_genres': after_data.get('genres'),
        })

    return {
        'dry_run': not apply,
        'genres_renamed': genres_renamed,
        'genres_merged': genres_merged,
        'links_migrated': links_migrated,
        'revisions_updated': revisions_updated,
        'actions': actions,
    }


def run_backfill(dsn: str, *, apply: bool = False) -> dict[str, Any]:
    """Executa o backfill em modo dry-run (padrão, somente leitura) ou apply (transação única)."""
    if not (dsn or '').strip():
        raise ValueError('DSN do PostgreSQL não informado (passe --dsn ou defina DATABASE_URL).')
    with psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None) as conn:
        if not apply:
            conn.read_only = True
            return _plan_and_apply(conn, apply=False)
        with conn.transaction():
            return _plan_and_apply(conn, apply=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Backfill idempotente de gêneros em inglês para pt-BR (--dry-run é o padrão).'
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', default=True, help='Simula sem gravar no banco (padrão).')
    mode.add_argument('--apply', action='store_true', help='Aplica as alterações em uma única transação.')
    parser.add_argument('--dsn', default='', help='DSN PostgreSQL (padrão: variável de ambiente DATABASE_URL).')
    parser.add_argument('--json', action='store_true', help='Imprime saída em JSON.')
    args = parser.parse_args(argv)

    dsn = args.dsn or os.getenv('DATABASE_URL', '')
    if not dsn:
        print('Erro: informe --dsn ou defina DATABASE_URL.', file=sys.stderr)
        return 2

    apply_changes = bool(args.apply)
    summary = run_backfill(dsn, apply=apply_changes)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        tag = 'DRY-RUN (sem alterações no banco)' if summary['dry_run'] else 'APLICADO'
        print(
            f"[{tag}] renomeados={summary['genres_renamed']} "
            f"mesclados={summary['genres_merged']} "
            f"vinculos_migrados={summary['links_migrated']} "
            f"revisoes_pendentes={summary['revisions_updated']}"
        )
        for item in summary['actions']:
            print(' -', json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

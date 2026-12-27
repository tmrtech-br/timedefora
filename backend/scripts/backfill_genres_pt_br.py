"""Backfill idempotente de gêneros em inglês para pt-BR nas tabelas `genres`, `game_genres` e `owner_game_revisions`.

Uso:
  python backend/scripts/backfill_genres_pt_br.py              # --dry-run (padrão; somente leitura, zero escritas)
  python backend/scripts/backfill_genres_pt_br.py --apply      # aplica em transação única (somente com ordem do dono)
  python backend/scripts/backfill_genres_pt_br.py --json       # imprime resumo estruturado em JSON

Garantias:
- Usa o mesmo dicionário fixo pt-BR (`title_catalog.translate_genre_pt_br`) da importação e unifica
  variações legadas (`Esporte` e `Sport`/`SPORTS` → `Esportes`).
- Preserva a convenção atual de `genres.slug` (`re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'genero'`),
  sem alterar schema nem função de slug.
- Faz MERGE seguro quando o gênero pt-BR destino já existe (ou quando múltiplos sinônimos convergem
  para o mesmo gênero pt-BR), migrando `game_genres` sem duplicatas e removendo órfãos.
- Atualiza `before_data['genres']` e `after_data['genres']` em `owner_game_revisions` com `status = 'pending'`
  usando o nome final real do gênero (preservando a invariante de aprovação de `admin.py:350` sem tocar
  revisões sem tradução), e atualiza `after_data['genres']` em revisões `status = 'rejected'` (reaproveitadas
  por `owner.py:503` em reenvios).
- Em `--apply`, trava as linhas com `FOR UPDATE` na mesma ordem de `admin.py`/`owner.py`
  (`games` → `owner_game_revisions` → `genres` → `game_genres`), evitando sobrescrita concorrente e deadlock.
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


_BACKFILL_EXTRA_ALIASES: dict[str, str] = {
    'esporte': 'Esportes',
}


def translate_genre_for_backfill(name: str) -> str:
    """Traduz gênero via dicionário fixo pt-BR e unifica variações legadas (ex.: `Esporte` -> `Esportes`)."""
    translated = translate_genre_pt_br(name)
    if not translated:
        return ''
    return _BACKFILL_EXTRA_ALIASES.get(translated.strip().lower(), translated)


def genre_slug(name: str) -> str:
    """Mesma convenção de slug de `admin._set_game_relations` e `psapp_inventory.register_installed_game`."""
    return re.sub(r'[^a-z0-9]+', '-', (name or '').strip().lower()).strip('-') or 'genero'


def _translate_genre_list(
    values: Any,
    source_to_target: dict[str, str] | None = None,
    target_by_lower: dict[str, str] | None = None,
) -> list[str] | None:
    """Traduz somente itens que efetivamente mudam/traduzem, usando o nome real de destino (M1)
    e sem deduplicar nem tocar listas sem tradução (M2)."""
    if not isinstance(values, list):
        return None
    src_map = source_to_target or {}
    dst_lower_map = target_by_lower or {}

    untouched: list[str] = []
    translated_mapped: list[str] = []
    any_changed = False

    for item in values:
        if not isinstance(item, str) or not item.strip():
            continue
        if item in src_map:
            mapped = src_map[item]
            if mapped != item:
                any_changed = True
                translated_mapped.append(mapped)
            else:
                untouched.append(item)
            continue

        translated = translate_genre_for_backfill(item)
        if translated and translated != item:
            any_changed = True
            mapped = dst_lower_map.get(translated.strip().lower(), translated)
            translated_mapped.append(mapped)
        else:
            untouched.append(item)

    if not any_changed:
        return None

    result = list(untouched)
    present = set(untouched)
    for mapped in translated_mapped:
        if mapped and mapped not in present:
            result.append(mapped)
            present.add(mapped)
    return sorted(result)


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
        if row['slug'] == target_slug and translate_genre_for_backfill(row['name']).strip().lower() == target_lower:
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
    lock_clause = ' for update' if apply else ''

    # Mesma ordem de locks de admin.py e owner.py (games -> owner_game_revisions -> genres -> game_genres)
    # para evitar deadlock e impedir sobrescrita de revisão reenviada concorrentemente durante `--apply` (M3).
    if apply:
        conn.execute(
            """select id from games
               where id in (
                   select game_id from owner_game_revisions where status in ('pending', 'rejected')
               )
               order by id for update"""
        )

    revisions = conn.execute(
        f"""select id::text as id, game_id::text as game_id, status, before_data, after_data, submitted_at
            from owner_game_revisions
            where status in ('pending', 'rejected')
            order by id{lock_clause}"""
    ).fetchall()
    revisions.sort(key=lambda r: (str(r.get('submitted_at') or ''), r['id']))

    rows = conn.execute(
        f'select id::text as id, slug, name, created_at from genres order by id{lock_clause}'
    ).fetchall()
    rows.sort(key=lambda r: (str(r.get('created_at') or ''), r['id']))
    genres_by_id: dict[str, dict[str, Any]] = {r['id']: dict(r) for r in rows}

    # Carrega contagem/links atuais para cálculo preciso em dry-run e snapshot real de cada jogo.
    links_by_genre: dict[str, set[str]] = {}
    for link in conn.execute(
        f'select game_id::text as game_id, genre_id::text as genre_id from game_genres order by game_id, genre_id{lock_clause}'
    ).fetchall():
        links_by_genre.setdefault(link['genre_id'], set()).add(link['game_id'])

    original_names: dict[str, str] = {gid: str(r['name']) for gid, r in genres_by_id.items()}
    game_genres_before: dict[str, list[str]] = {}
    for gid, game_ids in links_by_genre.items():
        if gid not in genres_by_id:
            continue
        gname = str(genres_by_id[gid]['name'])
        for game_id in game_ids:
            game_genres_before.setdefault(game_id, []).append(gname)
    for gnames in game_genres_before.values():
        gnames.sort()

    changed_genre_ids: set[str] = set()
    merged_into: dict[str, str] = {}
    genres_renamed = 0
    genres_merged = 0
    links_migrated = 0
    actions: list[dict[str, Any]] = []

    for row in rows:
        source_id = row['id']
        if source_id not in genres_by_id:
            continue
        source_name = str(genres_by_id[source_id]['name'])
        target_name = translate_genre_for_backfill(source_name)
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
            merged_into[source_id] = target_id
            changed_genre_ids.add(source_id)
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
            changed_genre_ids.add(source_id)
            genres_renamed += 1
            actions.append({
                'action': 'rename',
                'from_name': source_name,
                'to_name': target_name,
                'slug': new_slug,
            })

    source_to_target: dict[str, str] = {}
    for orig_id in changed_genre_ids:
        final_id = orig_id
        seen_ids: set[str] = set()
        while final_id in merged_into and final_id not in seen_ids:
            seen_ids.add(final_id)
            final_id = merged_into[final_id]
        if final_id in genres_by_id:
            source_to_target[original_names[orig_id]] = str(genres_by_id[final_id]['name'])

    target_by_lower: dict[str, str] = {}
    for row in rows:
        gid = row['id']
        if gid not in genres_by_id:
            continue
        final_name = str(genres_by_id[gid]['name'])
        key = final_name.strip().lower()
        if key and key not in target_by_lower:
            target_by_lower[key] = final_name

    game_genres_after: dict[str, list[str]] = {}
    for gid, game_ids in links_by_genre.items():
        if gid not in genres_by_id:
            continue
        gname = str(genres_by_id[gid]['name'])
        for game_id in game_ids:
            game_genres_after.setdefault(game_id, []).append(gname)
    for gnames in game_genres_after.values():
        gnames.sort()

    # Revisões pendentes e rejeitadas de proprietários (já travadas com FOR UPDATE em `--apply`):
    # - `pending`: preserva invariante `_owner_game_snapshot == before_data` (admin.py:350) e traduz `after_data`.
    # - `rejected`: traduz apenas `after_data` (reaproveitado em reenvios em owner.py:503), preservando `before_data` histórico.
    revisions_updated = 0
    for rev in revisions:
        status = rev.get('status') or 'pending'
        before_data = dict(rev['before_data']) if isinstance(rev['before_data'], dict) else {}
        after_data = dict(rev['after_data']) if isinstance(rev['after_data'], dict) else {}

        new_before_genres: list[str] | None = None
        if status == 'pending':
            orig_before_genres = before_data.get('genres')
            snap_before = game_genres_before.get(rev['game_id'])
            if isinstance(orig_before_genres, list) and snap_before is not None and orig_before_genres == snap_before:
                snap_after = game_genres_after.get(rev['game_id'], [])
                new_before_genres = snap_after if snap_after != orig_before_genres else None
            else:
                new_before_genres = _translate_genre_list(orig_before_genres, source_to_target, target_by_lower)

        new_after_genres = _translate_genre_list(after_data.get('genres'), source_to_target, target_by_lower)

        before_changed = status == 'pending' and new_before_genres is not None and new_before_genres != before_data.get('genres')
        after_changed = new_after_genres is not None and new_after_genres != after_data.get('genres')
        if not before_changed and not after_changed:
            continue

        if before_changed:
            before_data['genres'] = new_before_genres
        if after_changed:
            after_data['genres'] = new_after_genres

        if apply:
            if status == 'pending':
                conn.execute(
                    'update owner_game_revisions set before_data = %s, after_data = %s where id = %s::uuid',
                    (Jsonb(before_data), Jsonb(after_data), rev['id']),
                )
            else:
                conn.execute(
                    'update owner_game_revisions set after_data = %s where id = %s::uuid',
                    (Jsonb(after_data), rev['id']),
                )
        revisions_updated += 1
        if status == 'pending':
            actions.append({
                'action': 'update_pending_revision',
                'game_id': rev['game_id'],
                'before_genres': before_data.get('genres'),
                'after_genres': after_data.get('genres'),
            })
        else:
            actions.append({
                'action': 'update_rejected_revision',
                'game_id': rev['game_id'],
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
            f"revisoes={summary['revisions_updated']}"
        )
        for item in summary['actions']:
            print(' -', json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

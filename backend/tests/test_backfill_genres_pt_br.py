"""Testes de integração (PostgreSQL descartável) do backfill idempotente de gêneros em pt-BR."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from conftest import admin_api
from test_owner import _owner

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _upsert_genre(conn, slug: str, name: str):
    return one(
        conn,
        'insert into genres(slug, name) values (%s, %s) on conflict (slug) do update set name = excluded.name returning id, slug, name',
        (slug, name),
    )


def _insert_game(conn, slug: str, title: str, *, status: str = 'published', created_by=None):
    return insert(
        conn,
        'games',
        {
            'slug': slug,
            'title': title,
            'short_description': 'Resumo do jogo',
            'description': 'Descrição completa do jogo para testes.',
            'status': status,
            'min_minutes': 10,
            'max_minutes': 120,
            'created_by': created_by,
            'updated_by': created_by,
        },
    )


def _game_genres(conn, game_id) -> list[str]:
    return [
        r['name']
        for r in all_(
            conn,
            'select g.name from game_genres gg join genres g on g.id = gg.genre_id where gg.game_id = %s order by g.name',
            (game_id,),
        )
    ]


def test_backfill_dry_run_default_makes_no_writes_and_apply_is_idempotent_with_merge():
    from scripts.backfill_genres_pt_br import run_backfill

    with tx() as conn:
        # Isola a tabela `genres` para o cenário determinístico (game_genres já está vazia pelo fixture clean)
        conn.execute('delete from genres')
        g_aventura = _upsert_genre(conn, 'aventura', 'Aventura')
        g_adventure = _upsert_genre(conn, 'adventure', 'Adventure')
        g_shooter = _upsert_genre(conn, 'shooter', 'Shooter')
        g_sport = _upsert_genre(conn, 'sport', 'Sport')
        g_sports = _upsert_genre(conn, 'sports', 'SPORTS')
        g_rpg = _upsert_genre(conn, 'role-playing-rpg', 'Role-playing (RPG)')
        g_hack = _upsert_genre(conn, 'hack-and-slash-beat-em-up', "Hack and slash/Beat 'em up")
        g_custom = _upsert_genre(conn, 'soulslike', 'Soulslike')
        g_esporte_pt = _upsert_genre(conn, 'esporte', 'Esporte')

        game_a = _insert_game(conn, 'jogo-a', 'Jogo A')
        game_b = _insert_game(conn, 'jogo-b', 'Jogo B')
        game_c = _insert_game(conn, 'jogo-c', 'Jogo C')

        # Jogo A: já tem Aventura + Adventure (colisão no merge!) + Shooter + Soulslike
        for gid in (g_aventura['id'], g_adventure['id'], g_shooter['id'], g_custom['id']):
            conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (game_a['id'], gid))
        # Jogo B: Adventure + Sport + Role-playing (RPG) + Esporte (pt-BR mantido)
        for gid in (g_adventure['id'], g_sport['id'], g_rpg['id'], g_esporte_pt['id']):
            conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (game_b['id'], gid))
        # Jogo C: SPORTS + Hack and slash/Beat 'em up (SPORTS precisa mesclar no Sport renomeado para Esportes)
        for gid in (g_sports['id'], g_hack['id']):
            conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (game_c['id'], gid))

    dsn = os.environ['DATABASE_URL']

    # 1. Dry-run (padrão): calcula exatamente o plano sem alterar o banco
    dry = run_backfill(dsn, apply=False)
    assert dry['dry_run'] is True
    assert dry['genres_renamed'] == 4  # Shooter, Sport, Role-playing (RPG), Hack and slash/Beat 'em up
    assert dry['genres_merged'] == 2   # Adventure -> Aventura, SPORTS -> Esportes
    assert dry['revisions_updated'] == 0

    with tx() as conn:
        # Banco intacto após dry-run
        assert _game_genres(conn, game_a['id']) == ['Adventure', 'Aventura', 'Shooter', 'Soulslike']
        assert one(conn, 'select 1 from genres where name=%s', ('Adventure',))

    # 2. Apply: renomeia e mescla sem duplicatas
    applied = run_backfill(dsn, apply=True)
    assert applied['dry_run'] is False
    assert applied['genres_renamed'] == 4
    assert applied['genres_merged'] == 2
    assert applied['links_migrated'] >= 2

    with tx() as conn:
        assert _game_genres(conn, game_a['id']) == ['Aventura', 'Soulslike', 'Tiro']
        assert _game_genres(conn, game_b['id']) == ['Aventura', 'Esporte', 'Esportes', 'RPG']
        assert _game_genres(conn, game_c['id']) == ['Esportes', 'Hack and Slash / Beat em up']
        all_names = [r['name'] for r in all_(conn, 'select name from genres order by name')]
        assert len(all_names) == len(set(all_names))
        assert 'Adventure' not in all_names
        assert 'Shooter' not in all_names
        assert 'Sport' not in all_names
        assert 'SPORTS' not in all_names
        assert 'Role-playing (RPG)' not in all_names
        # Slugs preservam a convenção atual do sistema (sem trocar fórmula de slug)
        assert one(conn, 'select slug from genres where name=%s', ('Aventura',))['slug'] == 'aventura'
        assert one(conn, 'select slug from genres where name=%s', ('Esportes',))['slug'] == 'esportes'

    # 3. Idempotência: segunda execução não altera nada
    second = run_backfill(dsn, apply=True)
    assert second['genres_renamed'] == 0
    assert second['genres_merged'] == 0
    assert second['links_migrated'] == 0
    assert second['revisions_updated'] == 0


def test_backfill_updates_pending_owner_game_revisions_preserving_approval_invariant(world):
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, owner_user = _owner('dono_backfill')
    admin_cli, _ = admin_api('admin_backfill')
    cid, gid = world['console']['id'], world['game']['id']

    with tx() as conn:
        conn.execute(
            "update consoles set owner_user_id=%s, owner_review_status='approved', owner_approved_at=%s where id=%s",
            (owner_user['id'], timeutil.now(), cid),
        )
        conn.execute('update games set created_by=%s where id=%s', (owner_user['id'], gid))
        insert(
            conn,
            'owner_console_rates',
            {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120, 'rate_unit': 'minute', 'rate_cents': 100},
        )
        # Substitui gêneros do jogo publicado por gêneros em inglês (simulando cadastro legado)
        conn.execute('delete from game_genres where game_id=%s', (gid,))
        g_racing = _upsert_genre(conn, 'racing', 'Racing')
        g_adv = _upsert_genre(conn, 'adventure', 'Adventure')
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid, g_racing['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid, g_adv['id']))

    # Proprietário envia edição mantendo Adventure/Racing e adicionando Shooter -> cria revisão pending
    patch_res = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid}',
        json={
            'title': world['game']['title'],
            'slug': world['game']['slug'],
            'description': 'Descrição revisada pelo proprietário.',
            'genres': ['Adventure', 'Racing', 'Shooter'],
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()['status'] == 'pending'
    revision_id = patch_res.json()['revision_id']

    dsn = os.environ['DATABASE_URL']
    dry = run_backfill(dsn, apply=False)
    assert dry['revisions_updated'] == 1

    applied = run_backfill(dsn, apply=True)
    assert applied['revisions_updated'] == 1

    with tx() as conn:
        rev = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid,))
        assert rev['before_data']['genres'] == ['Aventura', 'Corrida']
        assert rev['after_data']['genres'] == ['Aventura', 'Corrida', 'Tiro']

    # Invariante admin.py:350: aprovação da revisão pendente deve continuar funcionando (200, não 409 game_changed)
    decision = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid}/decision',
        json={'revision_id': revision_id, 'approve': True, 'notes': ''},
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()['status'] == 'approved'

    with tx() as conn:
        assert _game_genres(conn, gid) == ['Aventura', 'Corrida', 'Tiro']

    # Nova execução não toca revisões já aprovadas (nem altera mais nada)
    again = run_backfill(dsn, apply=True)
    assert again['revisions_updated'] == 0
    assert again['genres_renamed'] == 0
    assert again['genres_merged'] == 0

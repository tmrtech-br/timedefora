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
        # Jogo B: Adventure + Sport + Role-playing (RPG) + Esporte (ambos Sport e Esporte convergem para Esportes)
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
    assert dry['genres_merged'] == 3   # Adventure -> Aventura, SPORTS -> Esportes, Esporte -> Esportes
    assert dry['revisions_updated'] == 0

    with tx() as conn:
        # Banco intacto após dry-run
        assert _game_genres(conn, game_a['id']) == ['Adventure', 'Aventura', 'Shooter', 'Soulslike']
        assert one(conn, 'select 1 from genres where name=%s', ('Adventure',))

    # 2. Apply: renomeia e mescla sem duplicatas
    applied = run_backfill(dsn, apply=True)
    assert applied['dry_run'] is False
    assert applied['genres_renamed'] == 4
    assert applied['genres_merged'] == 3
    assert applied['links_migrated'] >= 2

    with tx() as conn:
        assert _game_genres(conn, game_a['id']) == ['Aventura', 'Soulslike', 'Tiro']
        assert _game_genres(conn, game_b['id']) == ['Aventura', 'Esportes', 'RPG']
        assert _game_genres(conn, game_c['id']) == ['Esportes', 'Hack and Slash / Beat em up']
        all_names = [r['name'] for r in all_(conn, 'select name from genres order by name')]
        assert len(all_names) == len(set(all_names))
        assert 'Adventure' not in all_names
        assert 'Shooter' not in all_names
        assert 'Sport' not in all_names
        assert 'SPORTS' not in all_names
        assert 'Esporte' not in all_names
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


def _setup_owner_game_for_revision(world, *, username: str, slug: str | None = None, title: str | None = None):
    """Prepara console aprovado, taxa e jogo publicado de um proprietário para testar revisões."""
    owner_cli, owner_user = _owner(username)
    admin_cli, _ = admin_api(f'admin_{username}')
    cid = world['console']['id']
    with tx() as conn:
        conn.execute(
            "update consoles set owner_user_id=%s, owner_review_status='approved', owner_approved_at=%s where id=%s",
            (owner_user['id'], timeutil.now(), cid),
        )
        if slug is None:
            gid = world['game']['id']
            game_slug = world['game']['slug']
            game_title = world['game']['title']
            conn.execute('update games set created_by=%s where id=%s', (owner_user['id'], gid))
        else:
            game = _insert_game(conn, slug, title or slug, status='published', created_by=owner_user['id'])
            gid = game['id']
            game_slug = game['slug']
            game_title = game['title']
            conn.execute(
                'insert into game_platforms(game_id, platform_id) values (%s, %s) on conflict do nothing',
                (gid, world['console']['platform_id']),
            )
        conn.execute(
            '''insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents)
               values (%s, 10, 120, 'minute', 100) on conflict do nothing''',
            (cid,),
        )
    return owner_cli, admin_cli, cid, gid, game_slug, game_title


def test_backfill_m1_merge_target_different_case_preserves_revision_invariant(world):
    """M1: quando destino do merge existe com outra caixa (ex.: `tiro` + `Shooter`),
    `before_data`/`after_data` devem usar o nome final real do gênero no banco para manter admin.py:350."""
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, admin_cli, cid, gid_only_shooter, slug_a, title_a = _setup_owner_game_for_revision(
        world, username='dono_m1'
    )
    with tx() as conn:
        conn.execute('delete from game_genres')
        conn.execute('delete from genres')
        g_tiro_lower = _upsert_genre(conn, 'tiro', 'tiro')
        g_shooter = _upsert_genre(conn, 'shooter', 'Shooter')
        g_aventura = _upsert_genre(conn, 'aventura', 'Aventura')
        # Jogo 1: só `Shooter` (enquanto `tiro` já existe em `genres`)
        conn.execute('delete from game_genres where game_id=%s', (gid_only_shooter,))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_only_shooter, g_shooter['id']))

        # Jogo 2: tem BOTH `Shooter` e `tiro` (colidem no mesmo gênero após merge)
        owner_id = one(conn, 'select owner_user_id from consoles where id=%s', (cid,))['owner_user_id']
        game_b = _insert_game(conn, 'jogo-m1-colisao', 'Jogo M1 Colisão', status='published', created_by=owner_id)
        gid_both = game_b['id']
        conn.execute(
            'insert into game_platforms(game_id, platform_id) values (%s, %s)',
            (gid_both, world['console']['platform_id']),
        )
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_both, g_shooter['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_both, g_tiro_lower['id']))
        _ = g_aventura

    patch_a = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid_only_shooter}',
        json={
            'title': title_a,
            'slug': slug_a,
            'description': 'Descrição revisada M1-A.',
            'genres': ['Shooter', 'Adventure'],
        },
    )
    assert patch_a.status_code == 200, patch_a.text
    rev_a = patch_a.json()['revision_id']

    patch_b = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid_both}',
        json={
            'title': 'Jogo M1 Colisão',
            'slug': 'jogo-m1-colisao',
            'description': 'Descrição revisada M1-B.',
        },
    )
    assert patch_b.status_code == 200, patch_b.text
    rev_b = patch_b.json()['revision_id']

    dsn = os.environ['DATABASE_URL']
    dry = run_backfill(dsn, apply=False)
    assert dry['revisions_updated'] == 2

    applied = run_backfill(dsn, apply=True)
    assert applied['revisions_updated'] == 2

    with tx() as conn:
        row_a = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid_only_shooter,))
        row_b = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid_both,))
        assert row_a['before_data']['genres'] == ['tiro']
        assert row_a['after_data']['genres'] == ['Aventura', 'tiro']
        assert row_b['before_data']['genres'] == ['tiro']
        assert row_b['after_data']['genres'] == ['tiro']

    dec_a = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid_only_shooter}/decision',
        json={'revision_id': rev_a, 'approve': True, 'notes': ''},
    )
    assert dec_a.status_code == 200, dec_a.text

    dec_b = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid_both}/decision',
        json={'revision_id': rev_b, 'approve': True, 'notes': ''},
    )
    assert dec_b.status_code == 200, dec_b.text


def test_backfill_m2_duplicate_pt_br_genre_names_not_broken_in_revisions(world):
    """M2: revisão sem nada em inglês não deve ser alterada nem deduplicada (mesmo com duas linhas `Ação`),
    e revisão com `Ação` duplicado + inglês deve manter a multiplicidade do snapshot."""
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, admin_cli, cid, gid_pure_pt, slug_a, title_a = _setup_owner_game_for_revision(
        world, username='dono_m2'
    )
    with tx() as conn:
        conn.execute('delete from game_genres')
        conn.execute('delete from genres')
        g_acao_admin = _upsert_genre(conn, 'a-o', 'Ação')
        g_acao_seed = _upsert_genre(conn, 'ação', 'Ação')
        g_shooter = _upsert_genre(conn, 'shooter', 'Shooter')

        # Jogo 1: só duas linhas `Ação` (nada em inglês)
        conn.execute('delete from game_genres where game_id=%s', (gid_pure_pt,))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_pure_pt, g_acao_admin['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_pure_pt, g_acao_seed['id']))

        # Jogo 2: duas linhas `Ação` + `Shooter` (em inglês)
        owner_id = one(conn, 'select owner_user_id from consoles where id=%s', (cid,))['owner_user_id']
        game_b = _insert_game(conn, 'jogo-m2-misto', 'Jogo M2 Misto', status='published', created_by=owner_id)
        gid_mixed = game_b['id']
        conn.execute(
            'insert into game_platforms(game_id, platform_id) values (%s, %s)',
            (gid_mixed, world['console']['platform_id']),
        )
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_mixed, g_acao_admin['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_mixed, g_acao_seed['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_mixed, g_shooter['id']))

    patch_pure = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid_pure_pt}',
        json={'title': title_a, 'slug': slug_a, 'description': 'Nova descrição sem mexer em gêneros.'},
    )
    assert patch_pure.status_code == 200, patch_pure.text
    rev_pure = patch_pure.json()['revision_id']

    patch_mixed = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid_mixed}',
        json={'title': 'Jogo M2 Misto', 'slug': 'jogo-m2-misto', 'description': 'Nova descrição mista.'},
    )
    assert patch_mixed.status_code == 200, patch_mixed.text
    rev_mixed = patch_mixed.json()['revision_id']

    dsn = os.environ['DATABASE_URL']
    dry = run_backfill(dsn, apply=False)
    # Apenas a revisão do jogo misto muda; a revisão puramente em pt-BR não é tocada!
    assert dry['revisions_updated'] == 1

    applied = run_backfill(dsn, apply=True)
    assert applied['revisions_updated'] == 1

    with tx() as conn:
        row_pure = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid_pure_pt,))
        row_mixed = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid_mixed,))
        assert row_pure['before_data']['genres'] == ['Ação', 'Ação']
        assert row_pure['after_data']['genres'] == ['Ação', 'Ação']
        assert row_mixed['before_data']['genres'] == ['Ação', 'Ação', 'Tiro']
        assert row_mixed['after_data']['genres'] == ['Ação', 'Ação', 'Tiro']

    dec_pure = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid_pure_pt}/decision',
        json={'revision_id': rev_pure, 'approve': True, 'notes': ''},
    )
    assert dec_pure.status_code == 200, dec_pure.text

    dec_mixed = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid_mixed}/decision',
        json={'revision_id': rev_mixed, 'approve': True, 'notes': ''},
    )
    assert dec_mixed.status_code == 200, dec_mixed.text


def test_backfill_m3_concurrent_owner_resubmit_not_overwritten_during_apply(world):
    """M3: durante `--apply`, `SELECT ... FOR UPDATE` impede que o backfill sobrescreva
    uma revisão pendente reenviada concorrentemente pelo proprietário (owner.py:519)."""
    import threading
    import time

    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, admin_cli, cid, gid, game_slug, game_title = _setup_owner_game_for_revision(
        world, username='dono_m3'
    )
    with tx() as conn:
        conn.execute('delete from game_genres')
        conn.execute('delete from genres')
        g_racing = _upsert_genre(conn, 'racing', 'Racing')
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid, g_racing['id']))

    patch_1 = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid}',
        json={
            'title': game_title,
            'slug': game_slug,
            'description': 'Descrição inicial V1.',
            'genres': ['Racing', 'Shooter'],
        },
    )
    assert patch_1.status_code == 200, patch_1.text

    dsn = os.environ['DATABASE_URL']
    backfill_result: dict = {}
    backfill_error: list[BaseException] = []

    def _run_apply():
        try:
            backfill_result.update(run_backfill(dsn, apply=True))
        except BaseException as exc:  # pragma: no cover
            backfill_error.append(exc)

    with psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None) as owner_conn:
        with owner_conn.transaction():
            rev_row = owner_conn.execute(
                'select * from owner_game_revisions where game_id = %s for update',
                (gid,),
            ).fetchone()
            assert rev_row is not None
            updated_after = dict(rev_row['after_data'])
            updated_after['description'] = 'Descrição reenviada V2 pelo proprietário.'
            updated_after['genres'] = ['Horror', 'Racing']
            owner_conn.execute(
                'update owner_game_revisions set after_data = %s where id = %s',
                (Jsonb(updated_after), rev_row['id']),
            )

            t = threading.Thread(target=_run_apply, daemon=True)
            t.start()

            with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as probe_conn:
                deadline = time.monotonic() + 10.0
                waiting = False
                while time.monotonic() < deadline:
                    row = probe_conn.execute(
                        """select pid from pg_stat_activity
                           where datname = current_database()
                             and wait_event_type = 'Lock'
                             and state = 'active'
                             and pid <> pg_backend_pid()"""
                    ).fetchone()
                    if row is not None:
                        waiting = True
                        break
                    time.sleep(0.05)
                assert waiting, 'Backfill deveria bloquear aguardando o lock da revisão concorrente.'

        t.join(timeout=10.0)
        assert not t.is_alive(), 'Thread do backfill não finalizou dentro do prazo.'

    assert not backfill_error, f'Backfill levantou erro: {backfill_error[0]!r}'
    assert backfill_result.get('revisions_updated') == 1

    with tx() as conn:
        final_rev = one(
            conn,
            'select before_data, after_data, revision_id from owner_game_revisions where game_id=%s',
            (gid,),
        )
        assert final_rev['after_data']['description'] == 'Descrição reenviada V2 pelo proprietário.'
        assert final_rev['after_data']['genres'] == ['Corrida', 'Terror']
        assert final_rev['before_data']['genres'] == ['Corrida']

    decision = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid}/decision',
        json={'revision_id': str(final_rev['revision_id']), 'approve': True, 'notes': ''},
    )
    assert decision.status_code == 200, decision.text


def test_backfill_unifies_esporte_and_sport_into_esportes_across_games_and_revisions(world):
    """Vocabulário (`Esportes` plural): o backfill unifica tanto `Esporte` quanto `Sport`
    em `Esportes` nas tabelas `genres`, `game_genres` (jogos) e `owner_game_revisions` pendentes."""
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, admin_cli, cid, gid_both, game_slug, game_title = _setup_owner_game_for_revision(
        world, username='dono_esportes'
    )
    with tx() as conn:
        conn.execute('delete from game_genres')
        conn.execute('delete from genres')
        g_esporte = _upsert_genre(conn, 'esporte', 'Esporte')
        g_sport = _upsert_genre(conn, 'sport', 'Sport')

        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_both, g_esporte['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid_both, g_sport['id']))

        game_esporte = _insert_game(conn, 'jogo-so-esporte', 'Jogo Só Esporte')
        game_sport = _insert_game(conn, 'jogo-so-sport', 'Jogo Só Sport')
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (game_esporte['id'], g_esporte['id']))
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (game_sport['id'], g_sport['id']))

    patch_res = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid_both}',
        json={
            'title': game_title,
            'slug': game_slug,
            'description': 'Descrição revisada de esportes.',
            'genres': ['Esporte', 'Racing'],
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    rev_id = patch_res.json()['revision_id']

    dsn = os.environ['DATABASE_URL']
    dry = run_backfill(dsn, apply=False)
    assert dry['genres_renamed'] == 1
    assert dry['genres_merged'] == 1
    assert dry['revisions_updated'] == 1

    applied = run_backfill(dsn, apply=True)
    assert applied['genres_renamed'] == 1
    assert applied['genres_merged'] == 1
    assert applied['revisions_updated'] == 1

    with tx() as conn:
        names = [r['name'] for r in all_(conn, 'select name from genres order by name')]
        assert names == ['Esportes']
        assert one(conn, 'select slug from genres where name=%s', ('Esportes',))['slug'] == 'esportes'
        assert _game_genres(conn, gid_both) == ['Esportes']
        assert _game_genres(conn, game_esporte['id']) == ['Esportes']
        assert _game_genres(conn, game_sport['id']) == ['Esportes']
        rev = one(conn, 'select before_data, after_data from owner_game_revisions where game_id=%s', (gid_both,))
        assert rev['before_data']['genres'] == ['Esportes']
        assert rev['after_data']['genres'] == ['Corrida', 'Esportes']

    decision = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid_both}/decision',
        json={'revision_id': rev_id, 'approve': True, 'notes': ''},
    )
    assert decision.status_code == 200, decision.text
    with tx() as conn:
        assert _game_genres(conn, gid_both) == ['Corrida', 'Esportes']

    again = run_backfill(dsn, apply=True)
    assert again['genres_renamed'] == 0
    assert again['genres_merged'] == 0
    assert again['links_migrated'] == 0
    assert again['revisions_updated'] == 0


def test_backfill_b1_updates_rejected_revision_after_data_preventing_english_recreation(world):
    """B1: revisão `rejected` tem `after_data` reaproveitado por `owner.py:503`.
    O backfill deve traduzir `after_data['genres']` (sem mexer em `before_data` histórico)
    para evitar que reenvio sem editar gêneros recrie gêneros em inglês ou `Esporte` singular."""
    from scripts.backfill_genres_pt_br import run_backfill

    owner_cli, admin_cli, cid, gid, game_slug, game_title = _setup_owner_game_for_revision(
        world, username='dono_b1'
    )
    with tx() as conn:
        conn.execute('delete from game_genres')
        conn.execute('delete from genres')
        g_racing = _upsert_genre(conn, 'racing', 'Racing')
        conn.execute('insert into game_genres(game_id, genre_id) values (%s, %s)', (gid, g_racing['id']))

    patch_1 = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid}',
        json={
            'title': game_title,
            'slug': game_slug,
            'description': 'Proposta inicial rejeitada.',
            'genres': ['Racing', 'Shooter', 'Esporte'],
        },
    )
    assert patch_1.status_code == 200, patch_1.text
    rev_1 = patch_1.json()['revision_id']

    reject = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid}/decision',
        json={'revision_id': rev_1, 'approve': False, 'notes': 'Ajuste a descrição do jogo antes de reenviar.'},
    )
    assert reject.status_code == 200, reject.text
    assert reject.json()['status'] == 'rejected'

    dsn = os.environ['DATABASE_URL']
    dry = run_backfill(dsn, apply=False)
    assert dry['revisions_updated'] == 1

    applied = run_backfill(dsn, apply=True)
    assert applied['revisions_updated'] == 1

    with tx() as conn:
        rev = one(conn, 'select status, before_data, after_data from owner_game_revisions where game_id=%s', (gid,))
        assert rev['status'] == 'rejected'
        assert rev['before_data']['genres'] == ['Racing']
        assert rev['after_data']['genres'] == ['Corrida', 'Esportes', 'Tiro']

    # Proprietário reenvia editando só a descrição (sem passar `genres`): owner.py:503 reaproveita `after_data`
    resubmit = owner_cli.patch(
        f'/owner/consoles/{cid}/game-drafts/{gid}',
        json={
            'title': game_title,
            'slug': game_slug,
            'description': 'Descrição ajustada após recusa.',
        },
    )
    assert resubmit.status_code == 200, resubmit.text
    rev_2 = resubmit.json()['revision_id']

    approve = admin_cli.post(
        f'/admin/owner-reviews/game-changes/{gid}/decision',
        json={'revision_id': rev_2, 'approve': True, 'notes': ''},
    )
    assert approve.status_code == 200, approve.text

    with tx() as conn:
        assert _game_genres(conn, gid) == ['Corrida', 'Esportes', 'Tiro']
        all_names = [r['name'] for r in all_(conn, 'select name from genres order by name')]
        assert 'Shooter' not in all_names
        assert 'Racing' not in all_names
        assert 'Esporte' not in all_names

    again = run_backfill(dsn, apply=True)
    assert again['revisions_updated'] == 0

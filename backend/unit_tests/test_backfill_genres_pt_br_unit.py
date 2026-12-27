"""Testes unitários do script `backend/scripts/backfill_genres_pt_br.py` (sem banco)."""
from __future__ import annotations

from typing import Any

from scripts import backfill_genres_pt_br as bf


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None):
        self._rows = list(rows or [])

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeConn:
    def __init__(
        self,
        *,
        genres: list[dict[str, Any]],
        game_genres: list[dict[str, Any]],
        revisions: list[dict[str, Any]],
    ):
        self.genres = genres
        self.game_genres = game_genres
        self.revisions = revisions
        self.executed: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> _FakeResult:
        self.executed.append((sql, params))
        low = ' '.join(sql.lower().split())
        if low.startswith('select id from games'):
            return _FakeResult([])
        if low.startswith('select id::text as id, game_id::text as game_id'):
            return _FakeResult([dict(r) for r in self.revisions])
        if low.startswith('select id::text as id, slug, name'):
            return _FakeResult([dict(r) for r in self.genres])
        if low.startswith('select game_id::text as game_id, genre_id::text as genre_id'):
            return _FakeResult([dict(r) for r in self.game_genres])
        return _FakeResult([])


def test_translate_genre_for_backfill_unifies_esporte_and_sport():
    assert bf.translate_genre_for_backfill('Esporte') == 'Esportes'
    assert bf.translate_genre_for_backfill('esporte') == 'Esportes'
    assert bf.translate_genre_for_backfill('  ESPORTE  ') == 'Esportes'
    assert bf.translate_genre_for_backfill('Sport') == 'Esportes'
    assert bf.translate_genre_for_backfill('SPORTS') == 'Esportes'
    assert bf.translate_genre_for_backfill('Esportes') == 'Esportes'
    assert bf.translate_genre_for_backfill('Soulslike') == 'Soulslike'
    assert bf.translate_genre_for_backfill('') == ''


def test_translate_genre_list_m1_m2_and_esportes():
    # M2: sem nada traduzido, retorna None (não altera nem deduplica)
    assert bf._translate_genre_list(['Ação', 'Ação']) is None
    assert bf._translate_genre_list(['Ação', 'Soulslike']) is None
    assert bf._translate_genre_list([]) is None
    assert bf._translate_genre_list(None) is None

    # M2 misto: mantém duplicata intocada e traduz somente o gênero em inglês
    assert bf._translate_genre_list(['Ação', 'Ação', 'Shooter']) == ['Ação', 'Ação', 'Tiro']

    # M1: usa o nome real do destino (ex.: `tiro` em minúsculas) e colapsa duplicata gerada pelo merge
    assert bf._translate_genre_list(
        ['Shooter'],
        source_to_target={'Shooter': 'tiro'},
        target_by_lower={'tiro': 'tiro'},
    ) == ['tiro']
    assert bf._translate_genre_list(
        ['Shooter', 'tiro'],
        source_to_target={'Shooter': 'tiro'},
        target_by_lower={'tiro': 'tiro'},
    ) == ['tiro']
    # Mesmo quando `Shooter` só aparece em `after_data` (fora de `source_to_target`), resolve para `tiro`
    assert bf._translate_genre_list(
        ['Shooter', 'Adventure'],
        source_to_target={},
        target_by_lower={'tiro': 'tiro', 'aventura': 'Aventura'},
    ) == ['Aventura', 'tiro']

    # Esporte + Sport -> Esportes único
    assert bf._translate_genre_list(['Esporte', 'Sport']) == ['Esportes']


def test_plan_and_apply_lock_order_and_dry_run_read_only_queries():
    genres = [
        {'id': 'g1', 'slug': 'esportes', 'name': 'Esporte', 'created_at': '2026-01-01'},
        {'id': 'g2', 'slug': 'sport', 'name': 'Sport', 'created_at': '2026-01-02'},
    ]
    game_genres = [
        {'game_id': 'game-1', 'genre_id': 'g2'},
    ]
    revisions = [
        {
            'id': 'rev-1',
            'game_id': 'game-1',
            'status': 'pending',
            'before_data': {'genres': ['Sport']},
            'after_data': {'genres': ['Sport', 'Esporte']},
            'submitted_at': '2026-01-03',
        },
        {
            'id': 'rev-2',
            'game_id': 'game-2',
            'status': 'rejected',
            'before_data': {'genres': ['Sport']},
            'after_data': {'genres': ['Esporte']},
            'submitted_at': '2026-01-04',
        },
        {
            'id': 'rev-3',
            'game_id': 'game-3',
            'status': 'rejected',
            'before_data': {'genres': ['Ação', 'Ação']},
            'after_data': {'genres': ['Ação', 'Ação']},
            'submitted_at': '2026-01-05',
        },
    ]

    # Dry-run: nenhum FOR UPDATE nem UPDATE/DELETE
    conn_dry = _FakeConn(genres=genres, game_genres=game_genres, revisions=revisions)
    dry_summary = bf._plan_and_apply(conn_dry, apply=False)
    assert all('for update' not in sql.lower() for sql, _ in conn_dry.executed)
    assert all(not sql.strip().lower().startswith(('update ', 'insert ', 'delete ')) for sql, _ in conn_dry.executed)
    assert dry_summary['revisions_updated'] == 2  # rev-1 (pending) e rev-2 (rejected); rev-3 intocada

    # Apply: locks FOR UPDATE na ordem games -> owner_game_revisions -> genres -> game_genres
    conn_apply = _FakeConn(genres=genres, game_genres=game_genres, revisions=revisions)
    apply_summary = bf._plan_and_apply(conn_apply, apply=True)
    for_update_sqls = [' '.join(sql.lower().split()) for sql, _ in conn_apply.executed if 'for update' in sql.lower()]
    assert len(for_update_sqls) == 4
    assert 'from games' in for_update_sqls[0]
    assert 'from owner_game_revisions' in for_update_sqls[1]
    assert 'from genres' in for_update_sqls[2]
    assert 'from game_genres' in for_update_sqls[3]
    assert apply_summary['revisions_updated'] == 2

    # Transitive chain: Sport merged into g1 (which then renamed Esporte -> Esportes)
    pending_action = next(a for a in apply_summary['actions'] if a['action'] == 'update_pending_revision')
    assert pending_action['before_genres'] == ['Esportes']
    assert pending_action['after_genres'] == ['Esportes']

    rejected_action = next(a for a in apply_summary['actions'] if a['action'] == 'update_rejected_revision')
    assert rejected_action['game_id'] == 'game-2'
    assert rejected_action['after_genres'] == ['Esportes']

    # Confirma que update de revisão rejected altera apenas `after_data` (preserva `before_data` histórico)
    rev_updates = [sql.lower() for sql, _ in conn_apply.executed if sql.lower().startswith('update owner_game_revisions')]
    assert len(rev_updates) == 2
    assert 'before_data' in rev_updates[0] and 'after_data' in rev_updates[0]
    assert 'before_data' not in rev_updates[1] and 'after_data' in rev_updates[1]


def test_main_requires_dsn(monkeypatch, capsys):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    code = bf.main([])
    assert code == 2
    err = capsys.readouterr().err
    assert 'DATABASE_URL' in err

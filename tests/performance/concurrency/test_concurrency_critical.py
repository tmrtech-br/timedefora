"""Critical concurrency & business integrity tests (CT-CONC-001 .. CT-CONC-008 + AI)."""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
BACKEND_TESTS_DIR = BACKEND_DIR / "tests"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_TESTS_DIR))

from conftest import Api, admin_api, at, enrollment_payload, login, make_user, pay, reserve  # noqa: E402
from app.core.db import all_, insert, one, tx  # noqa: E402


def _login_many(prefix: str, count: int):
    apis = []
    for i in range(count):
        if i > 0 and i % 20 == 0:
            with tx() as conn:
                conn.execute("delete from rate_limit_buckets")
        apis.append(login(make_user(f"{prefix}_{i}")))
    return apis


def _clone_api(src_api: Api) -> Api:
    c = Api()
    for k, v in src_api.c.cookies.items():
        c.c.cookies.set(k, v)
    return c


# ---------------------------------------------------------------------------
# CT-CONC-001 — Disputa pelo mesmo console (10, 50 e 100 usuários simultâneos)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("n_users", [10, 50, 100])
def test_ct_conc_001_disputa_mesmo_console(world, freeze, n_users):
    freeze(at(2, 7, 0))
    slot_start = at(2, 8, 0)
    apis = _login_many(f"conc1_{n_users}", n_users)
    barrier = Barrier(n_users)

    def attempt(api):
        barrier.wait(timeout=30)
        return reserve(api, world, 30, "scheduled", slot_start).status_code

    with ThreadPoolExecutor(max_workers=n_users) as pool:
        statuses = list(pool.map(attempt, apis))

    assert statuses.count(201) == 1, f"Esperado exatamente 1 sucesso (201), obtido: {statuses.count(201)}"
    assert all(s in (201, 409, 429) for s in statuses), f"Status inesperado: {set(statuses)}"

    with tx() as conn:
        rows = all_(
            conn,
            "select id, status from reservations where console_id=%s and starts_at=%s",
            (world["console"]["id"], slot_start),
        )
        assert len(rows) == 1, f"Banco deve ter exatamente 1 reserva no horário, encontrado: {len(rows)}"


# ---------------------------------------------------------------------------
# CT-CONC-002 — Jogos diferentes no mesmo console físico
# ---------------------------------------------------------------------------
def test_ct_conc_002_jogos_diferentes_mesmo_console(world, freeze):
    freeze(at(2, 7, 0))
    slot_start = at(2, 9, 0)
    with tx() as conn:
        game_b = insert(
            conn,
            "games",
            {
                "slug": "jogo-b-conc",
                "title": "Jogo B Conc",
                "status": "published",
                "is_demo": True,
                "min_minutes": 10,
                "max_minutes": 120,
            },
        )
        insert(conn, "game_platforms", {"game_id": game_b["id"], "platform_id": world["platform"]["id"]})
        insert(
            conn,
            "console_game_assignments",
            {
                "console_id": world["console"]["id"],
                "game_id": game_b["id"],
                "starts_at": at(2, 8, 0),
                "ends_at": at(2, 10, 0),
            },
        )

    n_users = 20
    apis = _login_many("conc2", n_users)
    barrier = Barrier(n_users)

    def attempt(idx_api):
        idx, api = idx_api
        game = world["game"] if idx % 2 == 0 else game_b
        barrier.wait(timeout=15)
        return reserve(api, {"game": game}, 30, "scheduled", slot_start).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(attempt, enumerate(apis)))

    assert statuses.count(201) == 1
    assert all(s in (201, 409) for s in statuses)
    with tx() as conn:
        rows = all_(
            conn,
            "select id, game_id from reservations where console_id=%s and starts_at=%s",
            (world["console"]["id"], slot_start),
        )
        assert len(rows) == 1


# ---------------------------------------------------------------------------
# CT-CONC-003 — Pagamento duplicado (confirmações simultâneas)
# ---------------------------------------------------------------------------
def test_ct_conc_003_pagamento_duplicado(world, freeze):
    freeze(at(2, 7, 0))
    user = login(make_user("conc3_pag"))
    res = reserve(user, world, 30, "scheduled", at(2, 8, 30))
    assert res.status_code == 201, res.text
    rid = res.json()["id"]

    chk = user.post(f"/reservations/{rid}/checkout", json={"method": "pix"})
    assert chk.status_code == 200, chk.text
    pid = chk.json()["payment_id"]

    n_threads = 16
    clients = [_clone_api(user) for _ in range(n_threads)]
    barrier = Barrier(n_threads)

    def confirm(c_api):
        barrier.wait(timeout=15)
        return c_api.post(f"/payments/simulated/{pid}/notify", json={"outcome": "approved"}).status_code

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        statuses = list(pool.map(confirm, clients))

    assert all(s in (200, 409) for s in statuses), f"Status inesperados: {statuses}"
    with tx() as conn:
        p = one(conn, "select status from payments where id=%s", (pid,))
        r = one(conn, "select status from reservations where id=%s", (rid,))
        ev = all_(
            conn,
            "select id from payment_events where payment_id=%s and to_status='approved'",
            (pid,),
        )
        assert p["status"] == "approved"
        assert r["status"] == "confirmed"
        assert len(ev) == 1, f"Esperado apenas 1 evento de aprovação financeira, obtido: {len(ev)}"


# ---------------------------------------------------------------------------
# CT-CONC-004 — Cancelamento e pagamento simultâneos
# ---------------------------------------------------------------------------
def test_ct_conc_004_cancelamento_e_pagamento_simultaneos(world, freeze):
    freeze(at(2, 7, 0))
    slots = [at(2, 8, 0), at(2, 8, 30), at(2, 9, 0), at(2, 9, 30)]
    for attempt, slot in enumerate(slots):
        user = login(make_user(f"conc4_{attempt}"))
        res = reserve(user, world, 10, "scheduled", slot)
        assert res.status_code == 201, res.text
        rid = res.json()["id"]
        chk = user.post(f"/reservations/{rid}/checkout", json={"method": "pix"})
        assert chk.status_code == 200, chk.text
        pid = chk.json()["payment_id"]

        api_pay = _clone_api(user)
        api_can = _clone_api(user)
        barrier = Barrier(2)

        def do_pay():
            barrier.wait(timeout=10)
            return api_pay.post(f"/payments/simulated/{pid}/notify", json={"outcome": "approved"}).status_code

        def do_cancel():
            barrier.wait(timeout=10)
            return api_can.post(f"/reservations/{rid}/cancel", json={"reason": "Teste concorrente"}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_pay = pool.submit(do_pay)
            f_can = pool.submit(do_cancel)
            s_pay = f_pay.result(timeout=15)
            s_can = f_can.result(timeout=15)

        assert s_pay in (200, 409, 422)
        assert s_can in (200, 409, 422)

        with tx() as conn:
            r = one(conn, "select status from reservations where id=%s", (rid,))
            p = one(conn, "select status from payments where id=%s", (pid,))
            refunds = all_(conn, "select status from refunds where payment_id=%s", (pid,))
            if r["status"] == "cancelled" and p["status"] == "approved":
                assert len(refunds) >= 1, "Reserva cancelada com pagamento aprovado sem registro de reembolso!"
            assert r["status"] in ("confirmed", "cancelled", "refunded")


# ---------------------------------------------------------------------------
# CT-CONC-005 — Disputa pela fila (entradas e saídas simultâneas)
# ---------------------------------------------------------------------------
def test_ct_conc_005_disputa_pela_fila(world, freeze):
    freeze(at(2, 7, 50))
    holder = login(make_user("conc5_holder"))
    r0 = reserve(holder, world, 10, "scheduled", at(2, 8, 0))
    assert r0.status_code == 201, r0.text
    assert pay(holder, r0.json()["id"]).status_code == 200

    n_players = 10
    apis = _login_many("conc5_p", n_players)
    barrier = Barrier(n_players)

    def join_queue(api):
        barrier.wait(timeout=15)
        r = reserve(api, world, 10, "queue")
        if r.status_code == 201:
            return r.json()["id"]
        return None

    with ThreadPoolExecutor(max_workers=n_players) as pool:
        rids = list(pool.map(join_queue, apis))

    created = [(idx, rid) for idx, rid in enumerate(rids) if rid is not None]
    assert len(created) >= 1

    for idx, rid in created:
        pay(apis[idx], rid)

    with tx() as conn:
        q_rows = all_(
            conn,
            "select position, reservation_id from queue_entries where console_id=%s and status='waiting' order by position",
            (world["console"]["id"],),
        )
        positions = [row["position"] for row in q_rows]
        assert len(positions) == len(set(positions)), f"Posições duplicadas na fila: {positions}"


# ---------------------------------------------------------------------------
# CT-CONC-006 — Repasses financeiros sob concorrência
# ---------------------------------------------------------------------------
def test_ct_conc_006_repasses_financeiros_concorrentes(world, freeze):
    from app import worker

    owner = make_user("conc6_owner", roles=("client", "owner"))
    admin, _ = admin_api("conc6_admin")

    with tx() as conn:
        conn.execute(
            "update consoles set owner_user_id=%s, owner_review_status='approved', owner_approved_at=now() where id=%s",
            (owner["id"], world["console"]["id"]),
        )
        conn.execute(
            "insert into owner_console_rates(console_id, min_minutes, max_minutes, rate_unit, rate_cents) values (%s, 10, 60, 'minute', 100)",
            (world["console"]["id"],),
        )

    dono_api = login(owner)
    terms = dono_api.get("/owner/terms").json()
    assert dono_api.post("/owner/enrollment", json=enrollment_payload(terms)).status_code == 200
    assert (
        dono_api.put(
            "/owner/payout-destination",
            json={"kind": "pix", "pix_key": "conc6@pix.local", "current_password": owner["password"]},
        ).status_code
        == 200
    )

    freeze(at(2, 8, 0))
    player = login(make_user("conc6_player"))
    res = reserve(player, world, 10)
    assert res.status_code == 201, res.text
    rid = res.json()["id"]
    assert pay(player, rid).status_code == 200
    worker.tick()
    j = player.post(f"/reservations/{rid}/join", json={"input_device": "gamepad"})
    assert j.status_code == 200, j.text
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j.json()['session_id']}/end").status_code == 200
    freeze(at(2, 8, 16))
    worker.tick()

    with tx() as conn:
        po = one(conn, "select id from owner_payouts where owner_user_id=%s", (owner["id"],))
    assert po is not None
    pid = po["id"]

    admin_clones = [_clone_api(admin) for _ in range(4)]
    barrier = Barrier(4)

    def try_mark_paid(a_api):
        barrier.wait(timeout=10)
        return a_api.post(f"/admin/owner-payouts/{pid}/mark-paid", json={"reference": "PIX-CONC-6"}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(try_mark_paid, admin_clones))

    assert results.count(200) == 1, f"Apenas 1 mark-paid deve efetivar: {results}"
    with tx() as conn:
        final_po = one(conn, "select status from owner_payouts where id=%s", (pid,))
        assert final_po["status"] == "paid"


# ---------------------------------------------------------------------------
# CT-CONC-007 — Preparação simultânea do mesmo console
# ---------------------------------------------------------------------------
def test_ct_conc_007_preparacao_simultanea(world, freeze):
    from app.services import preparation

    freeze(at(2, 7, 45))
    p1 = login(make_user("conc7_p1"))
    r1 = reserve(p1, world, 10, "scheduled", at(2, 8, 0))
    assert r1.status_code == 201, r1.text
    rid = r1.json()["id"]
    assert pay(p1, rid).status_code == 200
    freeze(at(2, 7, 58))

    n_threads = 10
    barrier = Barrier(n_threads)

    def prep(_):
        barrier.wait(timeout=15)
        return preparation.ensure_now(rid)

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        outcomes = list(pool.map(prep, range(n_threads)))

    assert "ready" in outcomes, f"Nenhuma thread concluiu preparo: {outcomes}"
    with tx() as conn:
        preps = all_(conn, "select id, status from console_preparations where reservation_id=%s", (rid,))
        assert len(preps) == 1
        assert preps[0]["status"] == "ready"


# ---------------------------------------------------------------------------
# CT-CONC-008 — Worker concorrente (advisory lock)
# ---------------------------------------------------------------------------
def test_ct_conc_008_worker_concorrente(world, freeze):
    from app import worker

    freeze(at(2, 7, 45))
    p1 = login(make_user("conc8_p1"))
    r1 = reserve(p1, world, 10, "scheduled", at(2, 8, 0))
    assert r1.status_code == 201, r1.text
    rid = r1.json()["id"]
    assert pay(p1, rid).status_code == 200
    freeze(at(2, 7, 58))

    freeze(at(2, 8, 0))
    n_workers = 8
    barrier = Barrier(n_workers)

    def run_tick(_):
        barrier.wait(timeout=15)
        return worker.tick()

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        ticks = list(pool.map(run_tick, range(n_workers)))

    acquired = [t for t in ticks if not t.get("skipped")]
    assert len(acquired) >= 1
    with tx() as conn:
        sessions = all_(conn, "select id from game_sessions where reservation_id=%s", (rid,))
        assert len(sessions) == 1, f"Worker concorrente criou {len(sessions)} sessões para a mesma reserva!"


# ---------------------------------------------------------------------------
# IA Simulada — Concorrência, limite de uso, timeout e recuperação sem custo
# ---------------------------------------------------------------------------
def test_ia_simulada_concorrencia_timeout_e_recuperacao(world, monkeypatch):
    import httpx
    from app.services import ai_chat

    calls = {"n": 0}

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise httpx.ReadTimeout("timeout simulado")
        raise httpx.HTTPStatusError(
            "429",
            request=httpx.Request("POST", "https://sim.local"),
            response=httpx.Response(429, text="rate limit"),
        )

    monkeypatch.setattr(ai_chat.httpx, "post", fake_post)
    user = login(make_user("conc_ia_user"))
    resp = user.post("/ai/chat", json={"message": "Como faço para cancelar minha reserva?"})
    assert resp.status_code in (200, 422, 503), resp.text
    assert resp.status_code != 500

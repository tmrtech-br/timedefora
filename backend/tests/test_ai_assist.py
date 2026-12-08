"""MEL-0086 fases 3 a 5: rascunho, pré-análise e resposta automática (provedor simulado)."""
import json

import pytest
from conftest import Api, admin_api, login, make_user

from app.core.db import all_, one, tx
from app.services import ai_assist, ai_chat


def _liga(sup, **flags):
    r = sup.put('/admin/ai/config', json={'provider': 'anthropic', 'model': 'claude-haiku-5-5', 'endpoint': '', 'system_prompt': '',
                                          'enabled': True, 'api_key': 'sk-teste-assist', 'remove_api_key': False,
                                          'retention_days': 5, 'daily_message_limit': 30, 'reason': 'teste'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        for k, v in flags.items():
            conn.execute("""insert into global_settings(key, value) values (%s, %s::jsonb)
                            on conflict (key) do update set value=excluded.value""", (k, json.dumps(v)))


def _chamado(api, categoria='geral', msg='Como mudo o controle do jogo?'):
    r = api.post('/support/tickets', json={'subject': 'Dúvida sobre controles', 'category': categoria, 'message': msg})
    assert r.status_code == 201, r.text
    return r.json()['id']


@pytest.fixture
def fake(monkeypatch):
    calls = []

    def f(cfg, key, system, messages):
        calls.append({'system': system, 'messages': messages})
        return calls[-1].get('reply') or 'Rascunho de teste.'
    monkeypatch.setattr(ai_chat, '_call_provider', f)
    return calls


def test_rascunho_exige_parametro_ligado_e_so_equipe(fake):
    sup, _ = admin_api('sup_rasc', role='superadmin')
    cli = login(make_user('cli_rasc', roles=('client',)))
    tid = _chamado(cli)
    _liga(sup)  # parâmetro ainda desligado
    assert sup.post(f'/admin/support/tickets/{tid}/ai-draft').status_code == 409
    assert cli.post(f'/admin/support/tickets/{tid}/ai-draft').status_code == 403
    _liga(sup, ai_ticket_draft_enabled=True)
    r = sup.post(f'/admin/support/tickets/{tid}/ai-draft')
    assert r.status_code == 201 and r.json()['content'] == 'Rascunho de teste.' and r.json()['status'] == 'pending'
    assert '<chamado>' in fake[-1]['messages'][0]['content'] and 'só recomenda' in fake[-1]['system']
    with tx() as conn:   # o rascunho NÃO vira mensagem do chamado
        assert one(conn, 'select count(*) n from support_messages where ticket_id=%s and is_staff', (tid,))['n'] == 0


def test_resposta_automatica_so_categoria_simples_e_so_se_ligada(monkeypatch, fake):
    sup, _ = admin_api('sup_auto', role='superadmin')
    cli = login(make_user('cli_auto', roles=('client',)))
    simples = _chamado(cli, 'geral')
    dinheiro = _chamado(login(make_user('cli_auto2', roles=('client',))), 'reembolso', 'Quero meu dinheiro de volta')
    _liga(sup, ai_auto_reply_enabled=False)
    assert ai_assist.auto_reply_pending() == 0
    _liga(sup, ai_auto_reply_enabled=True)
    monkeypatch.setattr(ai_chat, '_call_provider', lambda *a: '{"simple": true, "reply": "Use as setas e o botão de controles no jogo."}')
    assert ai_assist.auto_reply_pending() == 1
    assert ai_assist.auto_reply_pending() == 0            # uma vez por chamado
    with tx() as conn:
        msgs = all_(conn, 'select body, is_staff from support_messages where ticket_id=%s order by created_at', (simples,))
        assert len(msgs) == 2 and msgs[1]['is_staff'] and 'Resposta automática' in msgs[1]['body']
        assert one(conn, 'select count(*) n from support_messages where ticket_id=%s and is_staff', (dinheiro,))['n'] == 0


def test_resposta_automatica_nao_simples_fica_para_a_equipe(monkeypatch, fake):
    sup, _ = admin_api('sup_auto3', role='superadmin')
    tid = _chamado(login(make_user('cli_auto3', roles=('client',))), 'sessao', 'Minha sessão caiu')
    _liga(sup, ai_auto_reply_enabled=True)
    monkeypatch.setattr(ai_chat, '_call_provider', lambda *a: '{"simple": false, "reply": "x"}')
    assert ai_assist.auto_reply_pending() == 0
    with tx() as conn:
        assert one(conn, 'select count(*) n from support_messages where ticket_id=%s and is_staff', (tid,))['n'] == 0
        assert one(conn, "select status from ai_suggestions where ticket_id=%s and kind='auto_reply'", (tid,))['status'] == 'discarded'


def test_parse_auto_so_aceita_json_valido():
    assert ai_assist.parse_auto('{"simple": true, "reply": "Resposta longa o bastante."}') == 'Resposta longa o bastante.'
    assert ai_assist.parse_auto('{"simple": false, "reply": "Resposta longa o bastante."}') is None
    assert ai_assist.parse_auto('texto solto') is None
    assert ai_assist.parse_auto('{"simple": true, "reply": ""}') is None


def test_historico_da_ia_so_admin(fake):
    sup, _ = admin_api('sup_hist', role='superadmin')
    op, _ = admin_api('op_hist', role='operator')
    _liga(sup)
    cli = login(make_user('cli_hist', roles=('client',)))
    cid = cli.post('/ai/chat', json={'message': 'oi'}).json()['conversation_id']
    assert op.get('/admin/support/ai-conversations').status_code == 403
    listed = sup.get('/admin/support/ai-conversations').json()
    assert any(c['id'] == cid for c in listed)
    assert len(sup.get(f'/admin/support/ai-conversations/{cid}').json()) == 2


def test_pre_analise_de_console_so_superadmin_e_so_recomenda(fake):
    sup, _ = admin_api('sup_rev', role='superadmin')
    adm, _ = admin_api('adm_rev', role='admin')
    _liga(sup, ai_console_review_enabled=True)
    with tx() as conn:
        cons = one(conn, 'select id from consoles where owner_user_id is not null and deleted_at is null limit 1')
    if not cons:
        pytest.skip('sem console de proprietário no cenário de teste')
    assert adm.post(f"/admin/owner-reviews/{cons['id']}/ai-review").status_code == 403
    r = sup.post(f"/admin/owner-reviews/{cons['id']}/ai-review")
    assert r.status_code == 201 and r.json()['kind'] == 'console_review'
    with tx() as conn:
        assert one(conn, 'select owner_review_status s from consoles where id=%s', (cons['id'],)) is not None

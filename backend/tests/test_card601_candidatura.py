"""Card 601: candidatura pública de streamer, fila da equipe, convite e retenção."""
import hashlib
import hmac
import itertools
import re
import threading
import time
from datetime import timedelta

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import migrate
from app.config import settings
from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import legal, streamer_applications, streamer_retention, streamers

from conftest import Api, admin_api, login, make_user


@pytest.fixture
def admin(world):
    api, _ = admin_api('chefe_601')
    return api


def _terms(api):
    return api.get('/policies/streamer_terms').json()


SECRET = 'fixture-only-key'


def _signed():
    """Cabeçalhos que o proxy do site manda: IP do visitante assinado."""
    ts = str(int(time.time()))
    signature = hmac.new(SECRET.encode(), f'203.0.113.7|{ts}'.encode(), hashlib.sha256).hexdigest()
    return {'x-tdf-client-ip': '203.0.113.7', 'x-tdf-client-ts': ts, 'x-tdf-client-sig': signature}


class Site(Api):
    def post(self, url, json=None, headers=None, **kw):
        return super().post(url, json=json, headers={**_signed(), **(headers or {})}, **kw)


def _setting(key, value):
    with tx() as conn:
        conn.execute('insert into global_settings(key, value) values (%s,%s) on conflict (key) do update set value=excluded.value',
                     (key, Jsonb(value)))


@pytest.fixture(autouse=True)
def _ready(monkeypatch, request):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', SECRET)
    if 'world' in request.fixturenames or 'admin' in request.fixturenames:
        request.getfixturevalue('world')
        _setting('streamer_applications_enabled', True)
        with tx() as conn:      # motivos criados por outro teste (a semente vai até a posição 50)
            conn.execute('delete from streamer_rejection_reasons where position > 50')


def _solve(challenge):
    for n in itertools.count():
        digest = hashlib.sha256(f"{challenge['token']}:{n}".encode()).digest()
        if not int.from_bytes(digest, 'big') >> (256 - challenge['bits']):
            return {'challenge': challenge['token'], 'solution': str(n)}


def _body(api, email, **extra):
    return {'name': 'Marina Costa', 'email': email, 'channel_url': f"twitch.tv/{email.split('@')[0]}",
            'platforms': ['twitch'], 'audience': '2k_10k', 'accept_terms': True, 'adult': True,
            'policy_version_id': _terms(api)['id'], **extra}


def _token(email):
    with tx() as conn:
        mail = one(conn, """select body_text from dev_mailbox where to_address=%s and subject like 'Confirme%%'
            order by id desc limit 1""", (email.lower(),))
    return mail and re.search(r'#codigo=([\w-]+)', mail['body_text']).group(1)


def _apply(email='marina@exemplo.com', confirm=True, **extra):
    """Envia (resolvendo o desafio, se pedido) e, por padrão, confirma o e-mail pelo link."""
    api = Site()
    body = _body(api, email, **extra)
    r = api.post('/streamer-applications', json=body)
    if r.status_code == 200 and r.json().get('challenge'):
        r = api.post('/streamer-applications', json={**body, **_solve(r.json()['challenge'])})
    if confirm and r.status_code == 200 and _token(email):
        api.post('/streamer-applications/confirm', json={'token': _token(email)})
    return r


def _reason(admin, text=None):
    """Id de um motivo pronto (o primeiro da semente, ou um novo com o texto pedido)."""
    url = '/admin/streamers/rejection-reasons'
    if text:
        return admin.post(url, json={'title': 'Motivo de teste', 'text': text}).json()['id']
    return admin.get(url).json()[0]['id']


def _rows():
    with tx() as conn:
        return all_(conn, 'select * from streamer_applications order by created_at, id')


def _mail(to):
    """Último e-mail que não é o de confirmação."""
    with tx() as conn:
        return one(conn, """select * from dev_mailbox where to_address=%s and subject not like 'Confirme%%'
            order by id desc limit 1""", (to,))


def _new_email_limits():
    with tx() as conn:
        conn.execute("delete from rate_limit_buckets where bucket_key like 'streamer-%%'")


def test_envio_grava_concordancia_sem_ip_em_claro_e_sem_email(world):
    r = _apply(whatsapp='(85) 90000-0101', message='oi')
    assert r.status_code == 200, r.text
    assert r.json() == {'ok': True}
    row, = _rows()
    assert row['status'] == 'new' and row['channel_url'] == 'https://twitch.tv/marina'
    assert row['whatsapp'] == '85900000101' and row['terms_version'] and row['terms_accepted_at']
    assert re.fullmatch(r'[0-9a-f]{64}', row['ip_hash'])
    assert _mail('marina@exemplo.com') is None
    with tx() as conn:
        keys = str(all_(conn, 'select bucket_key from rate_limit_buckets'))
    assert 'marina@' not in keys


@pytest.mark.parametrize('field,value', [
    ('channel_url', 'javascript://alert(1)/x'), ('channel_url', 'https://semcaminho.com'), ('email', 'marina@'),
    ('name', '<script>x</script>'), ('name', 'Marina 123'), ('whatsapp', '123'), ('whatsapp', '85abc900000101'),
    ('accept_terms', False), ('adult', False), ('platforms', ['facebook']), ('platforms', []),
    ('platforms', ['twitch', 'youtube', 'kick', 'tiktok', 'other']),
    ('message', 'x' * 501), ('cpf', '00000000000'),
])
def test_validacao_no_servidor(world, field, value):
    assert _apply(**{field: value}).status_code == 422
    assert _rows() == []


def test_isca_responde_igual_e_nao_grava(world):
    r = _apply(website='http://spam')
    assert r.status_code == 200 and r.json() == {'ok': True} and _rows() == []


def test_limite_por_dia_por_ip_e_por_email(world):
    for i in range(3):
        assert _apply(f'p{i}@exemplo.com').status_code == 200
    assert _apply('outro@exemplo.com').status_code == 429      # mesmo IP


def test_repetido_vira_duplicada_com_a_mesma_resposta(world):
    first, second = _apply(), _apply()
    assert first.json() == second.json() == {'ok': True}
    assert sorted(r['status'] for r in _rows()) == ['duplicate', 'new']


def test_ate_4_plataformas_sem_repetir_e_nome_com_acento(world):
    r = _apply(name="João D'Ávila-Souza", platforms=['youtube', 'twitch', 'youtube', 'kick'])
    assert r.status_code == 200, r.text
    assert _rows()[0]['platforms'] == ['youtube', 'twitch', 'kick']


@pytest.mark.parametrize('email,channel', [
    ('outro@exemplo.com', 'https://www.twitch.tv/Marina.a/?utm=1'),       # mesmo canal
    ('ma.rina+live@gmail.com', 'kick.com/outro'),                        # mesma caixa do Gmail
])
def test_duplicada_automatica_responde_igual_liga_a_original_e_pode_voltar(admin, email, channel):
    assert _apply('marina@gmail.com', channel_url='twitch.tv/marina.a').json() == {'ok': True}
    assert _apply(email, channel_url=channel).json() == {'ok': True}
    original, = [r for r in _rows() if r['status'] == 'new']
    copy, = [r for r in _rows() if r['status'] == 'duplicate']
    assert copy['duplicate_auto'] and copy['duplicate_of'] == original['id']
    assert _mail(email) is None
    # Card 614: com a original ainda aberta o conflito continua; recusada a original, a cópia reabre.
    r = admin.post(f"/admin/streamers/applications/{copy['id']}/restore")
    assert r.status_code == 409 and r.json()['code'] == 'still_duplicate', r.text
    assert admin.post(f"/admin/streamers/applications/{original['id']}/reject",
                      json={'reason_id': _reason(admin)}).status_code == 200
    r = admin.post(f"/admin/streamers/applications/{copy['id']}/restore")
    assert r.status_code == 200, r.text
    assert sorted(r['status'] for r in _rows()) == ['new', 'rejected']


def test_quem_ja_e_parceiro_vira_duplicada_ligada_ao_cadastro(admin):
    created = admin.post('/admin/streamers', json={'name': 'Parceira', 'platforms': ['twitch'], 'commission_bps': 1000,
                                                   'channel_url': 'https://www.twitch.tv/parceira/'})
    assert created.status_code == 201, created.text
    _apply('parceira@exemplo.com')
    row, = _rows()
    assert row['status'] == 'duplicate' and str(row['duplicate_streamer_id']) == created.json()['id']
    detail = admin.get(f"/admin/streamers/applications/{row['id']}").json()
    assert detail['original_streamer']['name'] == 'Parceira' and 'email_key' not in detail


def test_fila_exige_admin(admin):
    _apply()
    assert Api().get('/admin/streamers/applications').status_code == 401
    assert login(make_user('cliente601')).get('/admin/streamers/applications').status_code == 403
    listed = admin.get('/admin/streamers/applications')
    assert listed.status_code == 200, listed.text
    assert 'ip_hash' not in listed.json()[0]


def test_aprovar_so_cria_o_cadastro_e_o_convite_exige_comissao_cupom_e_mesmo_email(admin):
    _apply()
    app_id = _rows()[0]['id']
    r = admin.post(f'/admin/streamers/applications/{app_id}/approve', json={})
    assert r.status_code == 200, r.text
    url = f"/admin/streamers/{r.json()['streamer_id']}"
    assert _mail('marina@exemplo.com') is None

    def blocked():
        _new_email_limits()
        for path in ('invite', 'email'):
            response = admin.post(f'{url}/{path}')
            assert response.status_code == 409, response.text
        assert _mail('marina@exemplo.com') is None

    blocked()                                                   # sem comissão e sem cupom
    assert admin.patch(url, json={'commission_bps': 1000}).status_code == 200
    assert admin.post(f'{url}/invite').json()['code'] == 'awaiting_commission_coupon'     # falta o cupom
    coupon = admin.post('/admin/coupons', json={'code': 'MARINA10', 'discount_type': 'percent', 'discount_value': 10,
                                                'streamer_id': r.json()['streamer_id']})
    assert coupon.status_code in (200, 201), coupon.text
    _new_email_limits()
    sent = admin.post(f'{url}/invite')
    assert sent.status_code == 200, sent.text
    mail = _mail('marina@exemplo.com')
    assert 'aprovada' in mail['subject'] and '/alugue-seu-console' in mail['body_text']
    assert 'mesmo e-mail' in mail['body_text']
    code = re.search(r'código de convite: ([A-Z2-9-]{19})', mail['body_text']).group(1)

    other = login(make_user('outra_pessoa'))
    wrong = other.post('/streamer/redeem', json={'code': code})
    assert wrong.status_code == 403 and wrong.json()['code'] == 'email_mismatch'

    owner = make_user('marina')
    with tx() as conn:
        conn.execute("update users set email='marina@exemplo.com' where id=%s", (owner['id'],))
    owner['email'] = 'marina@exemplo.com'
    api = login(owner)
    ok = api.post('/streamer/redeem', json={'code': code})
    assert ok.status_code == 200, ok.text

    assert api.post('/me/owner-interest', json={'source': 'streamer'}).status_code == 200
    detail = admin.get(f'/admin/streamers/applications/{app_id}').json()
    assert detail['status'] == 'approved' and detail['owner_interest_at']
    with tx() as conn:
        assert one(conn, 'select invite_same_email from streamers where id=%s', (detail['streamer_id'],))['invite_same_email']
    assert [e['by_username'] for e in detail['events']].count('chefe_601') == 1
    assert admin.get(f"/admin/streamers/{detail['streamer_id']}").json()['owner_interest_at']
    again = admin.post(f'/admin/streamers/applications/{app_id}/reject', json={'reason_id': _reason(admin)})
    assert again.status_code == 409


def test_recusa_manda_o_motivo_e_so_libera_nova_candidatura_depois_de_3_dias(admin, freeze):
    _apply()
    app_id = _rows()[0]['id']
    r = admin.post(f'/admin/streamers/applications/{app_id}/reject', json={'reason_id': _reason(admin, 'canal <sem> jogos')})
    assert r.status_code == 200, r.text
    assert r.json()['email_sent'] is True
    mail = _mail('marina@exemplo.com')
    assert 'canal <sem> jogos' in mail['body_text'] and 'canal &lt;sem&gt; jogos' in mail['body_html']
    start = timeutil.now()
    _new_email_limits()
    freeze(start + timedelta(days=2))
    _apply()
    freeze(start + timedelta(days=3, minutes=1))
    _apply()
    assert sorted(r['status'] for r in _rows()) == ['new', 'rejected']      # a de 2 dias não foi gravada


def test_recusadas_e_duplicadas_sao_apagadas_depois_de_90_dias(admin, freeze):
    _apply()
    _apply()
    marina = next(r for r in _rows() if r['status'] == 'new' and r['email'] == 'marina@exemplo.com')
    admin.post(f"/admin/streamers/applications/{marina['id']}/reject", json={'reason_id': _reason(admin)})
    start = timeutil.now()
    freeze(start + timedelta(days=80))
    _apply('fica@exemplo.com')                                  # sem decisão há 11 dias: fica
    freeze(start + timedelta(days=91))
    with tx() as conn:
        assert streamer_applications.purge(conn) == 2
    assert [r['email'] for r in _rows()] == ['fica@exemplo.com']


def test_nova_politica_cobre_candidatos_sem_exigir_novo_aceite(world):
    body = Api().get('/policies/privacy').json()['body']
    assert '## 12. Candidatura a parceiro streamer' in body and '90 dias' in body and '{' not in body
    assert 'parceiros streamers, candidatos à parceria' in body
    assert 'sem decisão: 30 dias após o envio; aprovadas: 6 meses após a aprovação' in body
    assert 'As aprovadas são apagadas 6 meses após a aprovação' in body
    table = body[body.index('## 6.'):body.index('## 7.')]
    assert '| Candidaturas de streamer |' in table and table.index('| Candidaturas') > table.index('| Logs operacionais')
    user = make_user('google601', accept_terms=False)
    with tx() as conn:
        conn.execute('update users set password_hash=null, adult_confirmed_at=now() where id=%s', (user['id'],))
        conn.execute("insert into linked_accounts(user_id, provider, provider_subject, link_type) values (%s,'google','g601','oauth')",
                     (user['id'],))
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context)
            select %s, id, 'signup' from policy_documents where (kind='terms' and is_current)
                or (kind='privacy' and not is_current and not requires_legal_review)''', (user['id'],))
        assert legal.terms_pending(conn, user['id']) is False


def test_sem_confirmar_o_email_nao_entra_na_fila_nem_marca_repetida(admin):
    assert _apply(confirm=False, name='Zuleica Alvo').json() == {'ok': True}
    row, = _rows()
    assert row['status'] == 'unconfirmed' and row['confirm_token_hash']
    token = _token('marina@exemplo.com')
    assert token not in str(row)
    with tx() as conn:
        mail = one(conn, "select * from dev_mailbox where to_address='marina@exemplo.com'")
    assert 'Zuleica' not in mail['body_html'] and 'twitch.tv' not in mail['body_html']   # nada do que foi digitado
    assert admin.get('/admin/streamers/applications').json() == []
    assert admin.get(f"/admin/streamers/applications/{row['id']}").status_code == 404
    # outra pessoa, mesmo canal, confirma primeiro: a pendente não a torna duplicada
    _apply('real@exemplo.com', channel_url='twitch.tv/marina')
    assert sorted(r['status'] for r in _rows()) == ['new', 'unconfirmed']

    api = Api()
    seen = api.post('/streamer-applications/confirm/preview', json={'token': token}).json()
    assert seen == {'name': 'Zuleica Alvo', 'channel_url': 'https://twitch.tv/marina', 'confirmed': False}
    for _ in range(2):                                             # clicar de novo não muda nada
        assert api.post('/streamer-applications/confirm', json={'token': token}).status_code == 200
    late = next(r for r in _rows() if r['email'] == 'marina@exemplo.com')
    assert late['status'] == 'duplicate' and late['email_confirmed_at']
    original = next(r for r in _rows() if r['status'] == 'new')
    detail = admin.get(f"/admin/streamers/applications/{original['id']}").json()
    assert [(d['email'], d['channel_url']) for d in detail['duplicates']] == [('marina@exemplo.com', 'https://twitch.tv/marina')]
    assert detail['email_confirmed_at'] and 'confirm_token_hash' not in detail
    listed = {r['id']: r['duplicates'] for r in admin.get('/admin/streamers/applications').json()}
    assert listed[str(original['id'])] == 1


def test_link_vencido_ou_falso_nao_confirma_e_o_pendente_e_apagado(world, freeze):
    _apply(confirm=False)
    token = _token('marina@exemplo.com')
    assert Api().post('/streamer-applications/confirm', json={'token': 'x' * 43}).status_code == 404
    freeze(timeutil.now() + timedelta(hours=25))
    r = Api().post('/streamer-applications/confirm', json={'token': token})
    assert r.status_code == 404 and r.json()['code'] == 'invalid_link'
    with tx() as conn:
        streamer_applications.purge(conn)
    assert _rows() == []


def test_cota_cheia_avisa_o_candidato_registra_alerta_e_o_worker_segue_a_ordem_de_chegada(world, monkeypatch, freeze):
    _setting('streamer_confirmation_daily_limit', 2)
    start = timeutil.now()
    sender = streamer_applications.send_email

    def broken(*args, **kwargs):
        raise RuntimeError('smtp')

    monkeypatch.setattr(streamer_applications, 'send_email', broken)
    for i, email in enumerate(['primeiro@exemplo.com', 'segundo@exemplo.com']):
        freeze(start + timedelta(seconds=i))
        assert _apply(email).json() == {'ok': True}
    full = _apply('terceiro@exemplo.com')
    assert full.status_code == 503 and full.json()['code'] == 'confirmations_full'
    assert _apply('quarto@exemplo.com').status_code in (429, 503)
    assert [r['email'] for r in _rows()] == ['primeiro@exemplo.com', 'segundo@exemplo.com']   # nada guardado
    with tx() as conn:
        event, = all_(conn, "select * from audit_logs where action='streamer.application_quota_full'")   # uma vez
    assert not event['actor_ip'] and not event['actor_user_id']

    order = []
    monkeypatch.setattr(streamer_applications, 'send_email', lambda to, *a, **k: order.append(to) or sender(to, *a, **k))
    freeze(start + timedelta(minutes=3))
    assert streamer_applications.send_pending() == 2
    assert order == ['primeiro@exemplo.com', 'segundo@exemplo.com'] and streamer_applications.send_pending() == 0


def test_falha_de_envio_espera_cada_vez_mais_e_so_desiste_no_fim(world, monkeypatch, freeze):
    calls = []
    sender = streamer_applications.send_email

    def broken(*args, **kwargs):
        calls.append(1)
        raise RuntimeError('smtp')

    monkeypatch.setattr(streamer_applications, 'send_email', broken)
    at = timeutil.now()
    freeze(at)
    _apply()
    for wait in streamer_applications.CONFIRM_BACKOFF:
        sent = len(calls)
        freeze(at + wait - timedelta(seconds=5))
        streamer_applications.send_pending()
        assert len(calls) == sent                                  # antes da hora não tenta
        at = at + wait
        freeze(at)
        streamer_applications.send_pending()
        assert len(calls) == sent + 1
    freeze(at + timedelta(days=1))
    streamer_applications.send_pending()
    assert len(calls) == 7 == _rows()[0]['confirmation_attempts']


def test_queda_de_smtp_de_horas_nao_perde_o_link(world, monkeypatch, freeze):
    sender = streamer_applications.send_email

    def broken(*args, **kwargs):
        raise RuntimeError('smtp')

    monkeypatch.setattr(streamer_applications, 'send_email', broken)
    at = timeutil.now()
    freeze(at)
    _apply()
    for wait in streamer_applications.CONFIRM_BACKOFF[:3]:
        at = at + wait
        freeze(at)
        streamer_applications.send_pending()
    monkeypatch.setattr(streamer_applications, 'send_email', sender)
    freeze(at + streamer_applications.CONFIRM_BACKOFF[3])
    assert streamer_applications.send_pending() == 1 and _token('marina@exemplo.com')


def test_desafio_cresce_com_o_volume_e_vale_uma_vez(world):
    api = Site()
    first = api.post('/streamer-applications', json=_body(api, 'um@exemplo.com'))
    assert first.json() == {'ok': True}                            # primeiro envio: sem desafio
    body = _body(api, 'dois@exemplo.com')
    asked = api.post('/streamer-applications', json=body).json()
    assert asked['ok'] is False and asked['challenge']['bits'] == 15 and len(_rows()) == 1
    answer = _solve(asked['challenge'])
    wrong = {'challenge': answer['challenge'], 'solution': 'nada'}
    assert api.post('/streamer-applications', json={**body, **wrong}).json()['ok'] is False
    assert api.post('/streamer-applications', json={**body, **answer}).json() == {'ok': True}
    assert api.post('/streamer-applications', json={**body, **answer}).json()['ok'] is False      # reuso
    with tx() as conn:
        conn.execute("""insert into streamer_applications(name, email, channel_url, platforms, audience, terms_policy_id,
              terms_version, terms_text_hash, terms_accepted_at, adult_declared_at, email_key, channel_key, created_at, confirmation_attempts)
            select 'Robo', 'r' || n || '@x.com', 'https://x.com/r', array['twitch'], '2k_10k', p.id, '1', 'h', now(), now(),
              'r' || n, 'r' || n, now(), 7 from generate_series(1, 300) n,
              (select id from policy_documents where kind='streamer_terms' and is_current) p""")
    _new_email_limits()
    flood = api.post('/streamer-applications', json=_body(api, 'tres@exemplo.com')).json()
    assert flood['challenge']['bits'] == 18
    assert _apply('tres@exemplo.com').json() == {'ok': True}
    assert [r['status'] for r in _rows() if r['email'] == 'tres@exemplo.com'] == ['new']


def test_limite_por_email_e_calado(world):
    for i in range(4):
        _new_email_limits() if i == 0 else None
        with tx() as conn:
            conn.execute("delete from rate_limit_buckets where bucket_key like 'streamer-apply-ip:%%'")
        assert _apply(confirm=False, channel_url=f'twitch.tv/c{i}').json() == {'ok': True}
    assert len(_rows()) == 3


def test_sem_ip_assinado_pelo_site_o_envio_fica_bloqueado(world, monkeypatch):
    api = Api()                                            # sem os cabeçalhos do site (segredo faltando na Vercel)
    r = api.post('/streamer-applications', json=_body(api, 'marina@exemplo.com'))
    assert r.status_code == 503 and r.json()['code'] == 'applications_unavailable'
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'outro-segredo')     # segredos diferentes
    assert _apply().status_code == 503 and _rows() == []


def test_so_liga_a_candidatura_com_o_site_assinando_o_ip(world):
    api, _ = admin_api('dono601', 'superadmin')
    _setting('streamer_applications_enabled', False)
    r = _apply()
    assert r.status_code == 409 and r.json()['code'] == 'feature_disabled' and _rows() == []
    assert api.get('/admin/settings').json()['streamer_readiness']['ready'] is False
    url = '/admin/settings/streamer_applications_enabled'
    refused = api.put(url, json={'value': True})
    assert refused.status_code == 409 and refused.json()['code'] == 'streamer_not_ready'
    assert api.get('/admin/settings', headers=_signed()).json()['streamer_readiness']['ready'] is True
    ok = api.put(url, json={'value': True}, headers=_signed())
    assert ok.status_code == 200, ok.text
    assert _apply().json() == {'ok': True}


def test_exclusao_de_conta_nao_deixa_o_texto_do_candidato(admin):
    _apply(message='meu texto pessoal')
    app_id = _rows()[0]['id']
    sid = admin.post(f'/admin/streamers/applications/{app_id}/approve', json={}).json()['streamer_id']
    user = make_user('marina', email='marina@exemplo.com')
    with tx() as conn:
        assert one(conn, 'select notes from streamers where id=%s', (sid,))['notes'] == ''      # não é copiado
        conn.execute("update streamers set notes='anotado pela equipe' where id=%s", (sid,))
        conn.execute("update streamer_applications set email_key='outro@x', email='outro@x.com' where id=%s", (app_id,))
        streamers.release_account(conn, user['id'], 'marina@exemplo.com', email_verified=True)
        assert one(conn, 'select notes from streamers where id=%s', (sid,))['notes'] == ''
    assert _rows() == []


def test_ipv6_conta_por_bloco_e_canal_guarda_o_que_o_identifica():
    group = streamer_applications.ip_group
    assert group('2001:db8:1:2::1') == group('2001:db8:1:2:ffff::9') != group('2001:db8:1:3::1')
    assert group('203.0.113.7') == group('::ffff:203.0.113.7') == '203.0.113.7'
    key = streamer_applications.channel_key
    assert key('https://facebook.com/profile.php?id=1') != key('https://facebook.com/profile.php?id=2')
    assert key('https://www.twitch.tv/a/?utm=1') == key('twitch.tv/a')


def test_recusada_recente_deixa_rastro_sem_dados_na_auditoria(admin):
    _apply()
    admin.post(f"/admin/streamers/applications/{_rows()[0]['id']}/reject", json={'reason_id': _reason(admin)})
    _new_email_limits()
    assert _apply().json() == {'ok': True}
    with tx() as conn:
        event, = all_(conn, "select * from audit_logs where action='streamer.application_blocked'")
    assert list(event['details']) == ['email_hash'] and not event['actor_ip']
    assert 'marina' not in str(event) and len(_rows()) == 1


def test_fila_nunca_esconde_aberta_e_mostra_a_mais_antiga_primeiro(admin, monkeypatch, freeze):
    monkeypatch.setattr(streamer_applications, 'CLOSED_LIMIT', 1)
    start = timeutil.now()
    for i, email in enumerate(['antiga@exemplo.com', 'nova@exemplo.com', 'fim@exemplo.com']):
        freeze(start + timedelta(minutes=i))
        _apply(email)
    last = _rows()[-1]['id']
    admin.post(f'/admin/streamers/applications/{last}/reject', json={'reason_id': _reason(admin)})
    assert [r['email'] for r in admin.get('/admin/streamers/applications').json()] == [
        'antiga@exemplo.com', 'nova@exemplo.com', 'fim@exemplo.com']


def test_exclusao_do_titular_alcanca_variantes_do_mesmo_email(world):
    _apply('ma.rina+live@gmail.com')
    with tx() as conn:
        assert streamer_applications.export_for_email(conn, 'marina@gmail.com')
        streamer_applications.delete_for_email(conn, 'marina@gmail.com')
    assert _rows() == []


def test_aceite_anterior_a_versao_que_pedia_novo_aceite_nao_vale(world):
    user = make_user('google601b', accept_terms=False)
    with tx() as conn:
        conn.execute('update users set password_hash=null, adult_confirmed_at=now() where id=%s', (user['id'],))
        conn.execute("insert into linked_accounts(user_id, provider, provider_subject, link_type) values (%s,'google','g601b','oauth')",
                     (user['id'],))
        conn.execute("""insert into policy_documents(kind, version, title, body, is_current, published_at)
            values ('privacy', '0.1', 'Antiga', 'x', false, now() - interval '2 years')""")
        conn.execute("""insert into policy_acceptances(user_id, policy_id, context)
            select %s, id, 'signup' from policy_documents where (kind='terms' and is_current)
                or (kind='privacy' and version='0.1')""", (user['id'],))
        assert legal.terms_pending(conn, user['id']) is True


def test_apagar_remove_tudo_do_mesmo_email_sem_dado_pessoal_na_auditoria(admin):
    _apply()
    _apply()                                                    # duplicada do mesmo e-mail
    _apply('fica@exemplo.com')
    target = next(r for r in _rows() if r['status'] == 'new' and r['email'] == 'marina@exemplo.com')
    assert target['adult_declared_at']
    url = f"/admin/streamers/applications/{target['id']}"
    for reason in ('pediu marina@exemplo.com', 'Marina Costa pediu'):
        assert admin.delete(url, json={'reason': reason}).status_code == 422
    r = admin.delete(url, json={'reason': 'pedido do titular'})
    assert r.status_code == 200, r.text
    assert [x['email'] for x in _rows()] == ['fica@exemplo.com']


def test_link_enviado_com_atraso_nao_passa_das_48_horas(world, monkeypatch, freeze):
    sender = streamer_applications.send_email

    def broken(*args, **kwargs):
        raise RuntimeError('smtp')

    monkeypatch.setattr(streamer_applications, 'send_email', broken)
    at = timeutil.now()
    freeze(at)
    _apply()
    _apply('velha@exemplo.com')
    monkeypatch.setattr(streamer_applications, 'send_email', sender)
    with tx() as conn:
        conn.execute("update streamer_applications set created_at=%s where email='velha@exemplo.com'",
                     (at - timedelta(hours=10),))
    freeze(at + timedelta(hours=40))
    assert streamer_applications.send_pending() == 1                 # a de 50 h não recebe link
    row = next(r for r in _rows() if r['email'] == 'marina@exemplo.com')
    assert row['confirm_expires_at'] == row['created_at'] + timedelta(hours=48)
    freeze(at + timedelta(hours=48))
    assert Api().post('/streamer-applications/confirm',
                      json={'token': _token('marina@exemplo.com')}).status_code == 404
    with tx() as conn:
        streamer_applications.purge(conn)
    assert _rows() == []


def test_nome_curto_so_recusa_o_motivo_como_palavra_inteira(admin):
    _apply(name='Ed')
    url = f"/admin/streamers/applications/{_rows()[0]['id']}"
    assert admin.delete(url, json={'reason': 'Ed pediu'}).status_code == 422
    r = admin.delete(url, json={'reason': 'pedido do titular'})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize('old,new', [
    ('pessoas que procuram o suporte', 'quem procura o suporte'),
    ('Após o encerramento da conta', 'Depois de encerrada a conta'),
])
def test_migracao_146_falha_se_a_politica_vigente_mudou(world, old, new):
    sql = (migrate.MIGRATIONS_DIR / '146_streamer_candidatura.sql').read_text(encoding='utf-8')
    block = sql[sql.index('do $$\ndeclare'):]
    # Tudo numa transação só: o erro desfaz a mudança na Política, que os outros testes usam.
    with pytest.raises(psycopg.errors.RaiseException), tx() as conn:
        base = one(conn, "select body from policy_documents where kind='privacy' and version='1.2'")['body']
        assert old in base
        conn.execute("update policy_documents set is_current=false where kind='privacy'")
        conn.execute("update policy_documents set is_current=true, body=%s where kind='privacy' and version='1.2'",
                     (base.replace(old, new),))
        conn.execute(block)


def test_prazos_sem_decisao_30_dias_e_aprovada_6_meses(admin, freeze):
    start = timeutil.now()
    freeze(start)
    for email in ('nova@exemplo.com', 'analise@exemplo.com', 'aprovada@exemplo.com'):
        _apply(email)
    ids = {r['email']: r['id'] for r in _rows()}
    base = '/admin/streamers/applications'
    assert admin.post(f"{base}/{ids['analise@exemplo.com']}/review").status_code == 200
    streamer = admin.post(f"{base}/{ids['aprovada@exemplo.com']}/approve", json={}).json()['streamer_id']

    def run(days):
        freeze(start + timedelta(days=days))
        with tx() as conn:
            streamer_applications.purge(conn)
        return sorted(r['email'] for r in _rows())

    assert len(run(29)) == 3
    assert run(31) == ['aprovada@exemplo.com']                       # sem decisão: 30 dias após o envio
    assert run(178) == ['aprovada@exemplo.com']
    assert run(186) == []                                            # 6 meses após a aprovação
    with tx() as conn:                                               # o cadastro fica; a ficha perde audiência e mensagem
        assert streamers.detail(conn, streamer)['application'] is None


def test_motivos_de_recusa_sao_cadastrados_e_o_candidato_recebe_o_texto_escolhido(admin):
    url = '/admin/streamers/rejection-reasons'
    seeded = admin.get(url).json()
    assert len(seeded) == 5 and all(r['active'] for r in seeded)
    assert login(make_user('cliente601r')).get(url).status_code == 403
    created = admin.post(url, json={'title': 'Agenda', 'text': 'Não temos vaga neste período.'}).json()
    assert created['position'] == 60
    _apply()
    app_id = _rows()[0]['id']
    reject = f'/admin/streamers/applications/{app_id}/reject'
    assert admin.patch(f"{url}/{created['id']}", json={'active': False}).json()['active'] is False
    r = admin.post(reject, json={'reason_id': created['id']})
    assert r.status_code == 422 and r.json()['code'] == 'invalid_rejection_reason'
    assert admin.post(reject, json={'reason': 'texto livre não vale mais'}).status_code == 422
    assert admin.patch(f"{url}/{created['id']}", json={'active': True, 'text': 'Sem vaga neste mês, tente depois.'}).status_code == 200
    assert admin.post(reject, json={'reason_id': created['id']}).status_code == 200
    assert 'Sem vaga neste mês' in _mail('marina@exemplo.com')['body_text']
    admin.patch(f"{url}/{created['id']}", json={'text': 'Outro texto, depois da recusa.'})
    detail = admin.get(f'/admin/streamers/applications/{app_id}').json()
    assert detail['rejection_reason'] == 'Sem vaga neste mês, tente depois.'      # o que a pessoa recebeu
    with tx() as conn:
        actions = [r['action'] for r in all_(conn, """select action from audit_logs
            where table_name='streamer_rejection_reasons' order by id""")]
    assert actions[0] == 'streamer.rejection_reason_created' and actions.count('streamer.rejection_reason_updated') == 3


def test_quer_alugar_aparece_para_todo_admin_da_fila(admin):
    _apply()
    user = make_user('interessada601')
    with tx() as conn:
        conn.execute("""update users set email='marina@exemplo.com', email_verified_at=now(), owner_interest_at=now()
            where id=%s""", (user['id'],))
        row, = streamer_applications.listing(conn, include_owner_match=False)
        assert row['owner_interest_at'] and 'owner_match_labels' not in row


def test_termos_do_streamer_pedem_18_anos_e_avisam_os_vinculados_uma_vez(world):
    user = make_user('vinculada601')
    with tx() as conn:
        terms = one(conn, "select * from policy_documents where kind='streamer_terms' and is_current")
        assert streamer_retention.ADULT_CLAUSE in terms['body'] and terms['version'] == '1.3'
        assert terms['body'].index(streamer_retention.ADULT_CLAUSE) < terms['body'].index('## 1.')
        conn.execute("delete from global_settings where key=%s", (streamer_retention.ADULT_NOTICE_KEY,))
        streamers.create(conn, {'name': 'Vinculada', 'platforms': ['twitch'], 'commission_bps': 0}, None, None,
                         include_owner_match=False)
        conn.execute("update streamers set user_id=%s, linked_at=now(), linked_via='invite' where name='Vinculada'",
                     (user['id'],))
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context)
            select %s, id, 'streamer_enrollment' from policy_documents where kind='streamer_terms' and version='1.2' ''',
                     (user['id'],))
    assert streamer_retention.announce_adult_terms() == 1
    assert streamer_retention.announce_adult_terms() == 0


def test_migracao_146_publica_a_proxima_versao_livre_e_ignora_candidatas(world):
    sql = (migrate.MIGRATIONS_DIR / '146_streamer_candidatura.sql').read_text(encoding='utf-8')
    block = sql[sql.rindex('do $$\ndeclare'):]
    clause = streamer_retention.ADULT_CLAUSE

    class Undo(Exception):
        pass

    with pytest.raises(Undo), tx() as conn:                          # desfaz tudo no fim
        # Banco com a 1.3 vigente (sem a frase) e uma candidata 1.4, não vigente e sem data de publicação.
        conn.execute("update policy_documents set is_current=false where kind='streamer_terms'")
        conn.execute("""update policy_documents set is_current=true, body=replace(body, %s, '')
            where kind='streamer_terms' and version='1.3'""", (clause + '\n\n',))
        conn.execute("""insert into policy_documents(kind, version, title, body, is_current, requires_legal_review,
                published_at)
            values ('streamer_terms', '1.4', 'Termos', 'Abertura.\n\n## 1. Um\nTexto.', false, true, null)
            on conflict (kind, version) do update set title=excluded.title, body=excluded.body,
                is_current=false, requires_legal_review=true, published_at=null""")
        before = one(conn, "select body from policy_documents where kind='streamer_terms' and is_current")['body']
        assert clause not in before
        conn.execute(block)
        now = one(conn, "select * from policy_documents where kind='streamer_terms' and is_current")
        assert now['version'] == '1.5' and now['published_at']
        assert now['body'] == before.replace('## 1.', f'{clause}\n\n## 1.', 1)
        candidate = one(conn, "select * from policy_documents where kind='streamer_terms' and version='1.4'")
        assert clause not in candidate['body'] and not candidate['is_current'] and candidate['published_at'] is None
        raise Undo


def test_migracao_146_com_1_3_vigente_publica_a_1_4(world):
    sql = (migrate.MIGRATIONS_DIR / '146_streamer_candidatura.sql').read_text(encoding='utf-8')
    block = sql[sql.rindex('do $$\ndeclare'):]

    class Undo(Exception):
        pass

    with pytest.raises(Undo), tx() as conn:
        conn.execute("delete from policy_documents where kind='streamer_terms' and version='1.4' and not is_current and published_at is null")
        conn.execute("""update policy_documents set body=replace(body, %s, '')
            where kind='streamer_terms' and version='1.3' and is_current""",
                     (streamer_retention.ADULT_CLAUSE + '\n\n',))
        conn.execute(block)
        now = one(conn, "select version, body from policy_documents where kind='streamer_terms' and is_current")
        assert now['version'] == '1.4' and streamer_retention.ADULT_CLAUSE in now['body']
        raise Undo


# ------------------------------------------------------------------ card 614: reabrir duplicada
BASE = '/admin/streamers/applications'


def _partner_then_duplicate(admin, email='parceira@exemplo.com'):
    """Streamer cadastrado e, depois, a candidatura com o mesmo canal, que entra como duplicada."""
    created = admin.post('/admin/streamers', json={'name': 'Parceira', 'platforms': ['twitch'], 'commission_bps': 1000,
                                                   'channel_url': 'https://twitch.tv/parceira'})
    assert created.status_code == 201, created.text
    _apply(email, channel_url='twitch.tv/parceira')
    row, = _rows()
    assert row['status'] == 'duplicate'
    return row['id'], created.json()['id']


def _delete_streamer(admin, streamer_id):
    r = admin.delete(f'/admin/streamers/{streamer_id}', json={'reason': 'Cadastro de teste'})
    assert r.status_code == 200, r.text


def _events(admin, application_id):
    return [e['note'] for e in admin.get(f'{BASE}/{application_id}').json()['events']]


def test_reabrir_so_quando_o_conflito_deixa_de_existir(admin):
    aid, sid = _partner_then_duplicate(admin)
    listed, = admin.get(BASE).json()
    assert listed['conflict'] == {'kind': 'streamer', 'id': sid, 'name': 'Parceira', 'by': 'canal'}
    r = admin.post(f'{BASE}/{aid}/restore')
    assert r.status_code == 409 and r.json()['code'] == 'still_duplicate', r.text
    assert 'Parceira' in r.text and 'parceira@exemplo.com' not in r.text
    assert _rows()[0]['status'] == 'duplicate'

    _delete_streamer(admin, sid)
    detail = admin.get(f'{BASE}/{aid}').json()
    assert detail['conflict'] is None and detail['reopen_expired'] is False and detail['status'] == 'duplicate'
    assert admin.post(f'{BASE}/{aid}/restore').status_code == 200
    assert _rows()[0]['status'] == 'new'
    assert _events(admin, aid)[-1] == 'Reaberta após reavaliação: nenhum conflito'
    assert admin.get(f'{BASE}/{aid}').json()['events'][-1]['by_username'] == 'chefe_601'
    with tx() as conn:
        audit = all_(conn, "select * from audit_logs where action='streamer.application_reopened'")
    assert len(audit) == 1 and 'parceira@' not in str(audit)


def test_duplicada_manual_usa_a_mesma_checagem(admin):
    _apply('um@exemplo.com')
    _apply('dois@exemplo.com')
    by_email = {r['email']: r for r in _rows()}      # pelo e-mail: a ordem empata com o relógio parado
    first, second = by_email['um@exemplo.com'], by_email['dois@exemplo.com']
    assert admin.post(f"{BASE}/{second['id']}/duplicate", json={'original_id': str(first['id'])}).status_code == 200
    created = admin.post('/admin/streamers', json={'name': 'Outro', 'platforms': ['twitch'], 'commission_bps': 1000,
                                                   'channel_url': 'https://twitch.tv/dois'})
    assert created.status_code == 201, created.text
    r = admin.post(f"{BASE}/{second['id']}/restore")
    assert r.status_code == 409 and r.json()['code'] == 'still_duplicate', r.text
    _delete_streamer(admin, created.json()['id'])
    assert admin.post(f"{BASE}/{second['id']}/restore").status_code == 200


def test_com_duas_duplicadas_do_mesmo_email_so_uma_reabre(admin):
    aid, sid = _partner_then_duplicate(admin)
    _apply('parceira@exemplo.com', channel_url='twitch.tv/parceira')
    other, = [r['id'] for r in _rows() if r['id'] != aid]
    _delete_streamer(admin, sid)
    assert admin.post(f'{BASE}/{aid}/restore').status_code == 200
    r = admin.post(f'{BASE}/{other}/restore')
    assert r.status_code == 409 and r.json()['code'] == 'still_duplicate', r.text


def test_duplicada_enviada_ha_mais_de_30_dias_nao_reabre(admin, freeze):
    start = timeutil.now()
    freeze(start)
    aid, sid = _partner_then_duplicate(admin)
    _delete_streamer(admin, sid)
    freeze(start + timedelta(days=31))
    admin, _ = admin_api('chefe_614_depois')      # a sessão anterior venceu com o relógio adiantado
    assert admin.get(f'{BASE}/{aid}').json()['reopen_expired'] is True
    r = admin.post(f'{BASE}/{aid}/restore')
    assert r.status_code == 409 and r.json()['code'] == 'reopen_expired', r.text
    assert _rows()[0]['status'] == 'duplicate'


def test_aprovada_com_cadastro_excluido_cria_outro_sem_enviar_email(admin):
    _apply()
    aid = _rows()[0]['id']
    old = admin.post(f'{BASE}/{aid}/approve', json={}).json()['streamer_id']
    assert admin.post(f'{BASE}/{aid}/approve', json={}).status_code == 409        # com cadastro, não repete
    _delete_streamer(admin, old)
    assert _rows()[0]['streamer_id'] is None
    r = admin.post(f'{BASE}/{aid}/approve', json={})
    assert r.status_code == 200, r.text
    assert r.json()['streamer_id'] != old and str(_rows()[0]['streamer_id']) == r.json()['streamer_id']
    assert _events(admin, aid)[-1] == 'Novo cadastro criado (o anterior foi excluído)'
    assert _mail('marina@exemplo.com') is None


def test_reabrir_e_recriar_exigem_admin(admin):
    aid, _ = _partner_then_duplicate(admin)
    client = login(make_user('cliente614'))
    for action, body in (('restore', {}), ('approve', {})):
        assert Api().post(f'{BASE}/{aid}/{action}', json=body).status_code == 401
        assert client.post(f'{BASE}/{aid}/{action}', json=body).status_code == 403


def _orphan_application(admin):
    """Aprovada cujo cadastro foi excluído."""
    _apply()
    aid = _rows()[0]['id']
    old = admin.post(f'{BASE}/{aid}/approve', json={}).json()['streamer_id']
    _delete_streamer(admin, old)
    return aid


def test_recriar_mantem_o_prazo_de_retencao_e_marca_a_auditoria(admin, freeze):
    start = timeutil.now()
    freeze(start)
    aid = _orphan_application(admin)
    before = _rows()[0]
    freeze(start + timedelta(days=150))
    later, _ = admin_api('chefe_614_recria')      # outra pessoa, meses depois
    assert later.post(f'{BASE}/{aid}/approve', json={}).status_code == 200
    after = _rows()[0]
    assert (after['decided_at'], after['decided_by']) == (before['decided_at'], before['decided_by'])
    with tx() as conn:
        audit = all_(conn, """select details from audit_logs where action='streamer.application_approved'
            order by id""")
    assert [bool(a['details'].get('recreated')) for a in audit] == [False, True]
    freeze(start + timedelta(days=186))           # 6 meses da aprovação original, não da recriação
    with tx() as conn:
        streamer_applications.purge(conn)
    assert _rows() == []


def test_recriar_com_outro_cadastro_igual_e_recusado_e_mostra_o_conflito(admin):
    aid = _orphan_application(admin)
    created = admin.post('/admin/streamers', json={'name': 'Outra Pessoa', 'platforms': ['twitch'],
                                                   'commission_bps': 1000, 'channel_url': 'https://twitch.tv/marina'})
    assert created.status_code == 201, created.text
    assert admin.get(f'{BASE}/{aid}').json()['conflict'] == {
        'kind': 'streamer', 'id': created.json()['id'], 'name': 'Outra Pessoa', 'by': 'canal'}
    r = admin.post(f'{BASE}/{aid}/approve', json={})
    assert r.status_code == 409 and r.json()['code'] == 'email_taken', r.text
    assert 'duplicada' not in r.json()['detail'] and _rows()[0]['streamer_id'] is None


@pytest.mark.parametrize('before_deadline,status', [(timedelta(seconds=1), 200), (timedelta(0), 409)])
def test_fronteira_dos_30_dias_para_reabrir(admin, freeze, before_deadline, status):
    start = timeutil.now()
    freeze(start)
    aid, sid = _partner_then_duplicate(admin)
    _delete_streamer(admin, sid)
    freeze(start + timedelta(days=30) - before_deadline)
    later, _ = admin_api('chefe_614_fronteira')
    r = later.post(f'{BASE}/{aid}/restore')
    assert r.status_code == status, r.text


def test_duas_aprovacoes_ao_mesmo_tempo_do_mesmo_email_criam_um_cadastro_so(admin, monkeypatch):
    first = _orphan_application(admin)
    _apply()                                      # nova candidatura com o mesmo e-mail e canal
    second, = [r['id'] for r in _rows() if r['status'] == 'new']
    with tx() as conn:
        by_user = one(conn, 'select id from users where username=%s', ('chefe_601',))['id']
    inside, release, results = threading.Event(), threading.Event(), {}
    create = streamers.create

    def slow_create(*args, **kwargs):
        if not inside.is_set():                   # só a primeira espera, já depois de conferir o cadastro
            inside.set()
            release.wait(10)
        return create(*args, **kwargs)

    monkeypatch.setattr(streamers, 'create', slow_create)

    def run(key, application_id):
        try:
            streamer_applications.approve(application_id, name=key, confirm_owner_match=True, by_user=by_user)
            results[key] = 'ok'
        except Exception as error:  # noqa: BLE001
            results[key] = getattr(error, 'code', type(error).__name__)

    one_thread = threading.Thread(target=run, args=('Primeira', first))
    other_thread = threading.Thread(target=run, args=('Segunda', second))
    one_thread.start()
    assert inside.wait(10)
    other_thread.start()
    other_thread.join(1.5)
    release.set()
    one_thread.join(10)
    other_thread.join(10)
    assert results == {'Primeira': 'ok', 'Segunda': 'email_taken'}
    with tx() as conn:
        assert one(conn, 'select count(*) as n from streamers')['n'] == 1

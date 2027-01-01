"""Card 499 (PR B): conta de proprietário do streamer, e-mail de boas-vindas e artes."""
import io
import zipfile

import pytest
from PIL import Image

from app import worker
from app.core import timeutil
from app.core.db import all_, insert, one, tx
from app.services import email_provider, email_quota, sessions, streamer_arts, streamer_email

from conftest import admin_api, at, login, make_user, reserve, publish_absence_terms
from test_card499_streamers import _commission, _coupon, _fail_and_reschedule, _resolve, _setup, _streamer
from test_repasses import _console_do_dono

SIZES = {'rodape': (1920, 150), 'tela-cheia': (1920, 1080), 'banner-canal': (2560, 1440),
         'vertical': (1080, 1920), 'quadrado': (1080, 1080)}


def _checkout(world, freeze, coupon='FULANA10'):
    freeze(at(2, 8, 0))
    return reserve(login(make_user('cliente_st')), world, 10, coupon_code=coupon)


def _platform_console(world, code):
    with tx() as conn:
        n = timeutil.now()
        agent = insert(conn, 'console_agents', {'name': 'sim-2', 'host_name': 'sim2', 'is_simulated': True, 'status': 'online'})
        c = insert(conn, 'consoles', {'code': code, 'name': code, 'platform_id': world['platform']['id'], 'status': 'online',
                                      'agent_id': agent['id']})
        insert(conn, 'console_connection_configs', {
            'console_id': c['id'], 'method': 'simulated', 'agent_id': agent['id'], 'connection_status': 'online',
            'video_validated_at': n, 'audio_validated_at': n, 'control_validated_at': n, 'heartbeat_validated_at': n,
            'validated_at': n})
        conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
        insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
                                                  'starts_at': at(2, 8), 'ends_at': at(2, 10)})
    return str(c['id'])


def _console_of(response):
    with tx() as conn:
        return str(one(conn, 'select console_id from reservations where id=%s', (response.json()['id'],))['console_id'])


def _patch(admin, streamer, **body):
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize('match', ['conta', 'email_da_conta', 'pix_do_repasse'])
def test_cupom_recusado_no_console_do_proprio_streamer(world, freeze, match):
    admin, streamer = _setup(world, freeze, owned=True)     # dono: dono_st@teste.com, Pix dono@exemplo.com
    with tx() as conn:
        owner = one(conn, "select id from users where username='dono_st'")
    _patch(admin, streamer, **{'conta': {'owner_user_id': str(owner['id'])},
                               'email_da_conta': {'email': 'DONO_ST@teste.com'},
                               'pix_do_repasse': {'pix_key_type': 'email', 'pix_key': 'dono@exemplo.com'}}[match])
    r = _checkout(world, freeze)
    assert r.status_code == 422, r.text
    assert r.json()['code'] == 'invalid_coupon' and r.json()['subcode'] == 'own_console', r.text
    assert 'não vale neste console' in r.json()['detail'] and 'streamer' not in r.text.lower(), r.text
    with tx() as conn:
        assert not all_(conn, 'select 1 from coupon_redemptions')
    player = login(make_user('outro_cliente'))
    assert reserve(player, world, 10).status_code == 201       # sem cupom, a compra segue


def test_cupom_usa_outro_console_quando_o_primeiro_livre_e_do_streamer(world, freeze):
    admin, streamer = _setup(world, freeze, owned=True)
    with tx() as conn:
        owner = one(conn, "select id from users where username='dono_st'")
        own = one(conn, 'select * from consoles where id=%s', (world['console']['id'],))
    _patch(admin, streamer, owner_user_id=str(owner['id']))
    # segundo console, da plataforma, com código posterior: sem cupom o primeiro livre continua sendo o do streamer
    other = _platform_console(world, own['code'] + 'Z')
    freeze(at(2, 8, 0))
    player = login(make_user('sem_cupom'))
    plain = reserve(player, world, 10)
    assert plain.status_code == 201 and _console_of(plain) == str(own['id']), plain.text
    assert player.post(f"/reservations/{plain.json()['id']}/cancel", json={'reason': 'liberar o horario'}).status_code == 200
    r = reserve(login(make_user('cliente_st')), world, 10, coupon_code='FULANA10')
    assert r.status_code == 201, r.text
    assert _console_of(r) == other


def test_cupom_vale_no_console_de_outra_pessoa(world, freeze):
    admin, streamer = _setup(world, freeze, owned=True)
    other = make_user('outro_dono', roles=('client', 'owner'))
    _patch(admin, streamer, owner_user_id=str(other['id']), email='canal@exemplo.com')
    assert _checkout(world, freeze).status_code == 201


def test_console_da_plataforma_aceita_streamer_com_conta_de_proprietario(world, freeze):
    admin, streamer = _setup(world, freeze)
    _patch(admin, streamer, owner_user_id=str(make_user('dono_x', roles=('client', 'owner'))['id']))
    assert _checkout(world, freeze).status_code == 201


def test_contas_de_proprietario_e_conta_inexistente(world, freeze):
    admin, streamer = _setup(world, freeze, owned=True)
    r = admin.get('/admin/streamers/owner-accounts')
    assert r.status_code == 200, r.text
    assert [u['username'] for u in r.json()] == ['dono_st']
    r = admin.patch(f"/admin/streamers/{streamer['id']}",
                    json={'owner_user_id': '00000000-0000-0000-0000-000000000001'})
    assert (r.status_code, r.json()['code']) == (422, 'invalid_owner_account')
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': 'sem-arroba'}).status_code == 422
    assert login(make_user('curioso')).get('/admin/streamers/owner-accounts').status_code == 403


def test_tempo_esgotado_sem_um_segundo_nao_conta_como_entrega(world, freeze):
    publish_absence_terms(at(1, 12, 0))
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze)
    with tx() as conn:
        conn.execute("""update game_sessions set end_reason='time_up', seconds_used=0, first_connected_at=null
                        where reservation_id=%s""", (rid,))
    _resolve(admin, rid)
    worker.tick()
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where reservation_id=%s', (new,)), 'no_show')
    st = _commission(rid)
    assert (st['amount_cents'], st['status']) == (150, 'eligible')


# ---------------------------------------------------------------- e-mail e artes
@pytest.fixture()
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(streamer_email, 'send_email',
                        lambda *a, **k: sent.append((a, k)) or 'msg-1')
    return sent


def test_email_de_boas_vindas_com_artes(world, freeze, outbox):
    admin, streamer = _setup(world, freeze)
    sid = streamer['id']
    assert admin.get('/admin/streamers').json()['items'][0]['email_sent'] is False
    r = admin.post(f'/admin/streamers/{sid}/email')
    assert (r.status_code, r.json()['code']) == (409, 'no_email')
    _patch(admin, streamer, email='Canal@Exemplo.com')
    r = admin.post(f'/admin/streamers/{sid}/email')
    assert r.status_code == 200, r.text
    (to, subject, text, body), extra = outbox[0]
    assert to == 'canal@exemplo.com' and 'parceria' in subject
    for part in ('FULANA10', '10% de desconto', 'Sua comissão: 10%', '24 horas', 'preço cheio', 'Na ausência do jogador, você recebe 50% da comissão',
                 'estorno', 'reembolso', 'Pix, para a chave cadastrada (final om)', 'suporte@timedefora.com.br',
                 'sem data de término'):
        assert part in text, part
    assert 'streamer@exemplo.com' not in text + body          # a chave vai mascarada
    (name, content, mime), = extra['attachments']
    assert (name, mime) == ('artes-fulana10.zip', 'application/zip')
    archive = zipfile.ZipFile(io.BytesIO(content))
    assert sorted(Image.open(io.BytesIO(archive.read(n))).size for n in archive.namelist()) == sorted(SIZES.values())
    item = admin.get('/admin/streamers').json()['items'][0]
    assert item['email_sent'] is True and item['email_sent_at']
    assert admin.get(f'/admin/streamers/{sid}').json()['email_sent_by_username'] == 'chefe_st'
    with tx() as conn:
        audit = one(conn, "select actor_user_id from audit_logs where action='streamer.email_sent'")
        assert audit and audit['actor_user_id']
        assert email_quota.sent_last_24h(conn) >= 1
    assert _patch(admin, streamer, email='novo@exemplo.com')['email_sent_at'] is None


def test_email_que_falha_nao_marca_envio(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    _patch(admin, streamer, email='canal@exemplo.com')

    def boom(*a, **k):
        raise email_provider.EmailSendError('SMTP: fora')

    monkeypatch.setattr(streamer_email, 'send_email', boom)
    r = admin.post(f"/admin/streamers/{streamer['id']}/email")
    assert (r.status_code, r.json()['code']) == (502, 'email_failed')
    assert admin.get('/admin/streamers').json()['items'][0]['email_sent'] is False


def test_email_respeita_a_cota_diaria(world, freeze, outbox, monkeypatch):
    admin, streamer = _setup(world, freeze)
    _patch(admin, streamer, email='canal@exemplo.com')
    monkeypatch.setattr(email_quota, 'sent_last_24h', lambda conn: email_quota.NEAR_LIMIT)
    r = admin.post(f"/admin/streamers/{streamer['id']}/email")
    assert (r.status_code, r.json()['code']) == (429, 'email_quota')
    assert not outbox


def test_email_e_artes_exigem_cupom_valido_e_permissao(world, freeze, outbox):
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_st')
    streamer = _streamer(admin, email='canal@exemplo.com')
    base = f"/admin/streamers/{streamer['id']}"
    for r in (admin.post(f'{base}/email'), admin.get(f'{base}/arts/quadrado')):
        assert (r.status_code, r.json()['code']) == (409, 'no_active_coupon')
    player = login(make_user('curioso'))
    assert player.post(f'{base}/email').status_code == 403
    assert player.get(f'{base}/arts/quadrado').status_code == 403
    assert not outbox


@pytest.mark.parametrize('kind', list(SIZES))
def test_download_de_cada_arte(world, freeze, kind):
    admin, streamer = _setup(world, freeze)
    r = admin.get(f"/admin/streamers/{streamer['id']}/arts/{kind}")
    assert r.status_code == 200, r.text
    assert r.headers['content-type'] == 'image/png' and 'attachment' in r.headers['content-disposition']
    assert Image.open(io.BytesIO(r.content)).size == SIZES[kind]
    with tx() as conn:
        assert one(conn, "select 1 from audit_logs where action='streamer.art_downloaded'")


def test_arte_com_codigo_longo_e_desconto_fixo_nao_quebra():
    for kind in SIZES:
        image = Image.open(io.BytesIO(streamer_arts.render(kind, 'W' * 40, 'R$ 1.234,56 de desconto', 'Válido até 31/12/2099')))
        assert image.size == SIZES[kind]


def test_smtp_envia_o_anexo(monkeypatch):
    sent = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, msg): sent.append(msg)

    monkeypatch.setattr(email_provider.smtplib, 'SMTP', Smtp)
    for key, value in (('email_provider', 'smtp'), ('smtp_host', 'smtp.teste'), ('smtp_user', '')):
        monkeypatch.setattr(email_provider.settings, key, value)
    email_provider.send_email('a@b.com', 'Assunto', 'texto', '<p>html</p>',
                              attachments=[('artes.zip', b'PK123', 'application/zip')])
    (part,) = list(sent[0].iter_attachments())
    assert (part.get_filename(), part.get_content_type(), part.get_content()) == ('artes.zip', 'application/zip', b'PK123')

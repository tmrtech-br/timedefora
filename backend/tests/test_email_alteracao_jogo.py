"""E-mail de análise de alteração de jogo do proprietário (owner_game_review): layout, escape, fluxo e migração."""
import re
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.migrate import MIGRATIONS_DIR
from app.routers.admin import _owner_game_snapshot
from app.services.notifications import process_deliveries, render
from conftest import admin_api, at, last_email, make_user

PLACEHOLDER_RE = re.compile(r'\{[a-z_]+\}')


def _owner_game_review_template(channel: str = 'email'):
    with tx() as conn:
        return one(conn, 'select subject, body_text, body_html, updated_by from notification_templates '
                         "where code='owner_game_review' and channel=%s", (channel,))


def _setup_pending_revision(world, title: str = 'Jogo do Dono'):
    owner = make_user(f'dono_{uuid4().hex[:6]}', roles=('client', 'owner'))
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
        game = insert(conn, 'games', {
            'slug': f'jogo-{uuid4().hex[:8]}',
            'title': title,
            'status': 'published',
            'min_minutes': 10,
            'max_minutes': 60,
            'created_by': owner['id'],
        })
        insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': world['platform']['id']})
        before = _owner_game_snapshot(conn, game)
        after = {**before, 'short_description': 'Descrição atualizada pelo proprietário.'}
        rev_id = uuid4()
        conn.execute(
            '''insert into owner_game_revisions(game_id, console_id, owner_user_id, revision_id, status, before_data, after_data)
               values (%s, %s, %s, %s, 'pending', %s, %s)''',
            (game['id'], world['console']['id'], owner['id'], rev_id, Jsonb(before), Jsonb(after)),
        )
    return owner, game, rev_id


def test_modelo_owner_game_review_segue_padrao_e_tema_claro():
    t = _owner_game_review_template('email')
    assert t is not None
    assert t['subject'] == 'Alteração do jogo {jogo}: {resultado}'
    html = t['body_html']
    assert html.startswith('<!doctype html>')
    assert '<meta name="color-scheme" content="light only">' in html
    assert '<meta name="supported-color-schemes" content="light only">' in html
    assert 'linear-gradient(#f1edf9,#f1edf9)' in html
    assert re.search(r'linear-gradient\(#fff(fff)?,#fff(fff)?\)', html)
    assert 'linear-gradient(#f5effc,#f5effc)' in html
    assert 'linear-gradient(#6525ad,#6525ad)' in html
    assert '<style' not in html
    assert 'TIME DE FORA' in html
    assert 'href="{link}"' in html
    assert '>Abrir no Time de Fora</a>' in html
    assert 'overflow-wrap:anywhere' in html
    assert 'Mensagem automática da equipe Time de Fora.' in html
    assert '{link}' in t['body_text']

    in_app = _owner_game_review_template('in_app')
    assert in_app is not None
    assert in_app['subject'] == 'Alteração do jogo {jogo}: {resultado}'
    assert in_app['body_text'] == '{mensagem} Veja no portal do proprietário: {link}'


def test_aprovacao_alteracao_jogo_envia_email_completo_sem_bloco_motivo_vazio(world, freeze):
    freeze(at(9, 15, 30))
    admin, _ = admin_api('chefe_aprov_email')
    owner, game, rev_id = _setup_pending_revision(world, title='Jogo Aprovado')
    # BUG-0108: o login do admin pode gerar um security_alert (IP novo) conforme o relógio real; esvazia a fila
    # do setup para o teste medir só o e-mail da decisão.
    process_deliveries()

    resp = admin.post(f"/admin/owner-reviews/game-changes/{game['id']}/decision",
                      json={'revision_id': str(rev_id), 'approve': True, 'notes': ''})
    assert resp.status_code == 200, resp.text
    assert process_deliveries()['sent'] == 1

    mail = last_email(owner['email'])
    assert mail is not None
    assert mail['subject'] == 'Alteração do jogo Jogo Aprovado: aprovada'
    html = mail['body_html']
    text = mail['body_text']
    assert 'Jogo Aprovado' in html and 'Jogo Aprovado' in text
    assert 'PS5 nº 01' in html and 'PS5 nº 01' in text
    assert 'aprovada' in html and 'aprovada' in text
    assert '09/12/2026 às 15:30' in html and '09/12/2026 às 15:30' in text
    assert 'horário de Brasília' in html and 'horário de Brasília' in text
    assert 'Alteração aplicada' in html and 'Alteração aplicada' in text
    assert 'Motivo da recusa' not in html
    assert '<br></p>' not in html
    assert 'href="http' in html and '/proprietario"' in html
    assert '>Abrir no Time de Fora</a>' in html
    assert '/proprietario' in text
    assert not PLACEHOLDER_RE.search(mail['subject'])
    assert not PLACEHOLDER_RE.search(html)
    assert not PLACEHOLDER_RE.search(text)

    with tx() as conn:
        notif = one(conn, "select title, body, link from notifications where user_id=%s and event_code='owner_game_review'",
                    (owner['id'],))
    assert notif is not None
    assert notif['title'] == 'Alteração do jogo Jogo Aprovado: aprovada'
    assert notif['body'].startswith('A alteração foi aprovada. Veja no portal do proprietário: ')
    assert notif['link'] == '/proprietario'


def test_recusa_alteracao_jogo_com_motivo_longo_e_caracteres_especiais(world, freeze):
    freeze(at(9, 16, 45))
    admin, _ = admin_api('chefe_recusa_email')
    owner, game, rev_id = _setup_pending_revision(world, title='Jogo <Especial> & "Teste"')
    # BUG-0108: o login do admin pode gerar um security_alert (IP novo) conforme o relógio real; esvazia a fila
    # do setup para o teste medir só o e-mail da decisão.
    process_deliveries()
    long_reason = 'Faltam detalhes na descrição: <script>alert("xss")</script> & "aspas" — ' + ('ajuste ' * 60)

    resp = admin.post(f"/admin/owner-reviews/game-changes/{game['id']}/decision",
                      json={'revision_id': str(rev_id), 'approve': False, 'notes': long_reason})
    assert resp.status_code == 200, resp.text
    assert process_deliveries()['sent'] == 1

    mail = last_email(owner['email'])
    assert mail is not None
    assert mail['subject'] == 'Alteração do jogo Jogo <Especial> & "Teste": recusada'
    html = mail['body_html']
    text = mail['body_text']
    assert '<script>' not in html
    assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; &amp; &quot;aspas&quot;' in html
    assert '&lt;Especial&gt; &amp; &quot;Teste&quot;' in html
    assert 'Motivo da recusa' in html and 'Motivo da recusa' in text
    assert 'cadastro aprovado continua valendo' in html.lower()
    assert 'cadastro aprovado continua valendo' in text.lower()
    assert 'ajustar' in html.lower() and 'reenviar' in html.lower()
    assert 'PS5 nº 01' in html and '09/12/2026 às 16:45' in html
    assert 'overflow-wrap:anywhere' in html
    assert '/proprietario' in text
    assert not PLACEHOLDER_RE.search(mail['subject'])
    assert not PLACEHOLDER_RE.search(html)
    assert not PLACEHOLDER_RE.search(text)


def test_migracao_069_idempotente_preserva_edicao_e_preenche_entregas_antigas(freeze):
    freeze(at(9, 18, 0))
    before = _owner_game_review_template('email')
    sql = (MIGRATIONS_DIR / '069_email_alteracao_jogo.sql').read_text(encoding='utf-8')
    with tx() as conn:
        conn.execute(sql)
    assert _owner_game_review_template('email') == before

    owner = make_user('dono_legado', roles=('client', 'owner'))
    with tx() as conn:
        u = insert(conn, 'users', {
            'full_name': 'Admin Teste', 'username': 'admintest_emailalt',
            'email': 'admintest_emailalt@example.com', 'status': 'active',
        })
        conn.execute("update notification_templates set body_html=%s, updated_by=%s "
                     "where code='owner_game_review' and channel='email'", ('<p>Editado no painel</p>', u['id']))
        conn.execute(sql)
        edited = one(conn, "select body_html from notification_templates where code='owner_game_review' and channel='email'")
        assert edited['body_html'] == '<p>Editado no painel</p>'
        conn.execute("update notification_templates set updated_by=null where code='owner_game_review' and channel='email'")
        conn.execute(sql)

        # Entrega enfileirada antes da mudança (sem console/quando/motivo/proximos_passos)
        legacy_payload = {
            'nome_usuario': owner['username'],
            'site': 'https://timedefora.com.br',
            'link': 'https://timedefora.com.br/proprietario',
            'jogo': 'Jogo Antigo',
            'resultado': 'recusada',
            'mensagem': 'Corrija a capa do jogo.',
        }
        conn.execute(
            "insert into notification_deliveries(user_id, channel, event_code, template_code, dedupe_key, to_address, payload, created_at, next_attempt_at) "
            "values (%s, 'email', 'owner_game_review', 'owner_game_review', %s, %s, %s, %s, %s)",
            (owner['id'], f'legacy:{uuid4()}', owner['email'], Jsonb(legacy_payload), at(9, 17, 30), at(9, 17, 50)),
        )
        conn.execute(sql)

    assert process_deliveries()['sent'] == 1
    mail = last_email(owner['email'])
    assert mail is not None
    assert 'Corrija a capa do jogo.' in mail['body_html']
    assert '09/12/2026 às 17:30' in mail['body_html']
    assert '09/12/2026 às 17:50' not in mail['body_html']
    assert not PLACEHOLDER_RE.search(mail['subject'])
    assert not PLACEHOLDER_RE.search(mail['body_html'])
    assert not PLACEHOLDER_RE.search(mail['body_text'])

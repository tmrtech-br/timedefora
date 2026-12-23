from app.core.db import one, tx
from test_card504_pix_reconhecimento import _tested_console


def test_codigo_sem_reconhecimento_nao_habilita_o_envio(world, freeze):
    """Card 511: a tela só chama de "Reconhecido" com código E detecção; o servidor tem de contar igual."""
    api, _, _, cid = _tested_console(world, freeze, '511_codigo')
    gid = str(world['game']['id'])
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title',
                   json={'title_id': 'CUSA05904', 'title_name': 'Jogo'}).status_code == 200
    detections = api.get(f'/owner/consoles/{cid}/review').json()['detections']
    assert (detections['unsent'], detections['submitted']) == (0, 0), detections
    assert detections['missing'] == detections['total'] >= 1
    r = api.post(f'/owner/consoles/{cid}/launch-scripts/submit')
    assert r.status_code == 409 and r.json()['code'] == 'game_not_detected', r.text


def test_console_publicado_envia_o_reconhecimento_sem_mudar_a_publicacao(world, freeze):
    """Card 518: a tela envia e só depois tira do ar; o servidor precisa aceitar o envio com o console publicado."""
    api, _, _, cid = _tested_console(world, freeze, '518_publicado')
    gid = str(world['game']['id'])
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title',
                   json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    with tx() as conn:
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
    r = api.post(f'/owner/consoles/{cid}/launch-scripts/submit')
    assert r.status_code == 200 and r.json()['submitted'] == 1, r.text
    with tx() as conn:
        assert one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published'] is True

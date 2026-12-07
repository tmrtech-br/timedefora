"""MEL-0096: filtro de sugestões de título (sem banco)."""
from app.routers.title_suggestions import fold, suggest

NAMES = ['Far Cry 5', 'FIFA 23', 'Pokémon Legends', 'God of War', 'God of War Ragnarök', 'god of war', 'Grand Theft Auto V', '']


def test_fold_remove_acento_e_caixa():
    assert fold('  Pokémon ÇÃO ') == 'pokemon cao'


def test_busca_sem_acento_e_sem_diferenciar_caixa():
    assert suggest(NAMES, 'pokemon', 10, 0)['titles'] == ['Pokémon Legends']


def test_remove_repetidos_e_prioriza_quem_comeca_com_a_busca():
    r = suggest(NAMES, 'war', 10, 0)
    assert r['titles'] == ['God of War', 'God of War Ragnarök'] and r['total'] == 2
    assert suggest(NAMES, 'g', 10, 0)['titles'][0] in {'God of War', 'Grand Theft Auto V'}


def test_sem_resultado_e_paginacao():
    assert suggest(NAMES, 'zzz', 10, 0) == {'titles': [], 'total': 0, 'has_more': False}
    first = suggest(NAMES, '', 2, 0)
    assert len(first['titles']) == 2 and first['has_more'] is True
    assert suggest(NAMES, '', 2, 2)['titles'] != first['titles']

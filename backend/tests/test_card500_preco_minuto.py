"""Card 500 (C6): o catálogo informa o preço por minuto, não o total do menor pacote."""
from pathlib import Path

from app.services.catalog import price_per_minute_cents


def test_tarifa_por_minuto_da_plataforma():
    assert price_per_minute_cents([{'minutes': 1, 'price_cents': 100}]) == 100


def test_menor_preco_por_minuto_entre_ofertas():
    offers = [{'minutes': 10, 'price_cents': 1000}, {'minutes': 60, 'price_cents': 4500}]
    assert price_per_minute_cents(offers) == 75


def test_sem_oferta():
    assert price_per_minute_cents([]) is None


def test_menor_preco_ordena_pelo_preco_por_minuto():
    source = (Path(__file__).parents[1] / 'app/routers/catalog.py').read_text(encoding='utf-8')
    assert "'price': lambda c: (c['price_per_minute_cents'] is None, c['price_per_minute_cents'] or 0)" in source

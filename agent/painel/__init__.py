"""Painel do Time de Fora (MEL-0030): janela única e leve para acompanhar e controlar agente, API e túnel.

Só biblioteca padrão + psutil (já usado pelo agente). Nada roda em segundo plano enquanto ninguém olha o painel:
o servidor só trabalha quando recebe uma consulta da página aberta.
"""
VERSION = '1.0'

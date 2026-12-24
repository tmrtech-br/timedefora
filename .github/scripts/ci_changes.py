#!/usr/bin/env python3
"""Decide quais grupos da CI um PR precisa rodar, a partir dos arquivos alterados (um por linha no stdin).

Só pula o que o PR não tem como afetar:
- Python (unit, integração): pulado só se TODOS os arquivos estão em frontend/.
- Tela (lint, testes, build): pulada só se nenhum arquivo está em frontend/, .github/ ou nas pastas que
  os testes da tela leem (FRONTEND_INPUTS).
Lista vazia ou truncada pela API roda tudo. Push na main não usa este script (ver ci_reuse.py).
"""
import sys

API_FILE_LIMIT = 3000  # a API de arquivos do PR não lista além disso
# Fora de frontend/, os testes da tela (npm test) leem estas pastas: rótulos de auditoria e painel do agente.
FRONTEND_INPUTS = ('frontend/', '.github/', 'backend/app/', 'agent/painel/static/')


def classify(files):
    if not files or len(files) >= API_FILE_LIMIT:
        return {'python': True, 'frontend': True}
    return {
        'python': not all(f.startswith('frontend/') for f in files),
        'frontend': any(f.startswith(FRONTEND_INPUTS) for f in files),
    }


def main():
    files = [line.strip() for line in sys.stdin if line.strip()]
    for name, run in classify(files).items():
        print(f'{name}={str(run).lower()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

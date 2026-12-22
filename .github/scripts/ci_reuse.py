#!/usr/bin/env python3
"""Push na main: decide o que ainda precisa rodar (card 423 fase 3).

A rodada verde de um PR grava o artefato `ci-tree-<árvore>` com a árvore git que ela testou.
Se a árvore do commit da main for idêntica, os jobs que passaram naquela rodada não se repetem.
Sem prova (árvore diferente, artefato vencido, rodada não verde, job pulado, erro de API) roda tudo.
"""
import json
import os
import subprocess
import sys

JOBS = {'python': ('Testes unitários', 'Testes de integração'), 'frontend': ('Lint e build da tela',)}


def github_api(path):
    url = f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"
    return json.loads(subprocess.check_output(['gh', 'api', url], encoding='utf-8'))


def tested_tree():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], encoding='utf-8').strip()


def decide(tree, repository, api):
    run_flags = {flag: True for flag in JOBS}
    for artifact in api(f'actions/artifacts?name=ci-tree-{tree}&per_page=20')['artifacts']:
        if artifact['expired']:
            continue
        run_id = artifact['workflow_run']['id']
        run = api(f'actions/runs/{run_id}')
        # Só vale rodada verde do CI de um PR deste repositório: fork pode publicar qualquer nome de artefato.
        if (run['event'], run['status'], run['conclusion'], run['path']) != (
                'pull_request', 'completed', 'success', '.github/workflows/ci.yml'):
            continue
        if (run['head_repository'] or {}).get('full_name') != repository:
            continue
        passed = {job['name'] for job in api(f'actions/runs/{run_id}/jobs?per_page=100')['jobs']
                  if job['conclusion'] == 'success'}
        for flag, names in JOBS.items():
            if passed.issuperset(names):
                run_flags[flag] = False
                print(f'{flag}: já testado na mesma árvore pela rodada {run_id}', file=sys.stderr)
    return run_flags


def main():
    try:
        flags = decide(tested_tree(), os.environ.get('GITHUB_REPOSITORY', ''), github_api)
    except Exception as error:  # qualquer falha na consulta: roda tudo
        print(f'::warning::Sem prova da rodada do PR ({error!r}); rodando tudo.', file=sys.stderr)
        flags = {flag: True for flag in JOBS}
    for name, run in flags.items():
        print(f'{name}={str(run).lower()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Resultado do check obrigatório `CI`. Job pulado só vale quando o filtro de arquivos do PR pediu."""
import os
import sys

# Qual saída do job `changes` autoriza pular cada job.
JOB_FLAG = {'unit': 'python', 'integration': 'python', 'frontend': 'frontend'}


def problems(event, changes, python, frontend, results):
    flags = {'python': python, 'frontend': frontend}
    is_pr = event == 'pull_request'
    found = []
    if changes != ('success' if is_pr else 'skipped'):
        found.append(f'changes={changes}')
    if python == 'false' and frontend == 'false':
        found.append('filtro mandou pular tudo')
    for job, flag in JOB_FLAG.items():
        result = results.get(job, '')
        justified = result == 'skipped' and is_pr and changes == 'success' and flags[flag] == 'false'
        if result != 'success' and not justified:
            found.append(f'{job}={result}')
    return found


def main():
    env = os.environ
    results = {job: env.get(f'RESULT_{job.upper()}', '') for job in JOB_FLAG}
    print(f'Resultados: {results}')
    found = problems(env.get('EVENT', ''), env.get('CHANGES_RESULT', ''), env.get('RUN_PYTHON', ''),
                     env.get('RUN_FRONTEND', ''), results)
    if found:
        print('::error::CI reprovada: ' + ', '.join(found))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

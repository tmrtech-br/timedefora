#!/usr/bin/env python3
"""Resultado do check obrigatório `CI`. Job pulado só vale quando o job `changes` pediu."""
import os
import sys

# Qual saída do job `changes` autoriza pular cada job.
JOB_FLAG = {'unit': 'python', 'integration': 'python', 'frontend': 'frontend'}


def problems(event, changes, python, frontend, results, reuse=''):
    flags = {'python': python, 'frontend': frontend}
    is_pr = event == 'pull_request'
    # Push da main com reaproveitamento ligado (ci_reuse.py): pular vale, inclusive tudo.
    is_reuse = event == 'push' and reuse == 'true'
    filtered = is_pr or is_reuse
    found = []
    if changes != ('success' if filtered else 'skipped'):
        found.append(f'changes={changes}')
    if not is_reuse and python == 'false' and frontend == 'false':
        found.append('filtro mandou pular tudo')
    for job, flag in JOB_FLAG.items():
        result = results.get(job, '')
        justified = result == 'skipped' and filtered and changes == 'success' and flags[flag] == 'false'
        if result != 'success' and not justified:
            found.append(f'{job}={result}')
    return found


def main():
    env = os.environ
    results = {job: env.get(f'RESULT_{job.upper()}', '') for job in JOB_FLAG}
    print(f'Resultados: {results}')
    found = problems(env.get('EVENT', ''), env.get('CHANGES_RESULT', ''), env.get('RUN_PYTHON', ''),
                     env.get('RUN_FRONTEND', ''), results, env.get('REUSE', ''))
    if found:
        print('::error::CI reprovada: ' + ', '.join(found))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

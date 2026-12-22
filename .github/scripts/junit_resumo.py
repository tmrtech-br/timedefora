#!/usr/bin/env python3
"""Resume relatórios JUnit em Markdown curto para a CI. Usa só a biblioteca padrão."""
import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_FAILURES = 10
MAX_MESSAGE = 160


def read_reports(folder):
    """Devolve (total, pulados, falhas, ilegíveis) de todos os XML da pasta."""
    total = skipped = 0
    failures, unreadable = [], []
    for path in sorted(Path(folder).rglob('*.xml')):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            unreadable.append(path.name)
            continue
        for case in root.iter('testcase'):
            total += 1
            problem = case.find('failure')
            if problem is None:
                problem = case.find('error')
            if problem is not None:
                text = problem.get('message') or problem.text or 'sem mensagem'
                failures.append((f"{case.get('classname', '')}::{case.get('name', '')}", text))
            elif case.find('skipped') is not None:
                skipped += 1
    return total, skipped, failures, unreadable


def parse_jobs(text):
    jobs = {}
    for item in filter(None, (part.strip() for part in text.split(','))):
        name, _, result = item.partition('=')
        jobs[name] = result or 'desconhecido'
    return jobs


def one_line(text):
    # Crases removidas: a mensagem vem do teste e não pode quebrar o Markdown do comentário.
    clean = ' '.join(text.split()).replace('`', "'")
    return clean if len(clean) <= MAX_MESSAGE else clean[:MAX_MESSAGE - 1] + '…'


def build_summary(folder, jobs, run_url):
    total, skipped, failures, unreadable = read_reports(folder)
    bad_jobs = {name: result for name, result in jobs.items() if result not in ('success', 'skipped')}
    # PR só de tela pula os jobs Python (ci_changes.py): não há JUnit e isso é esperado.
    python_skipped = jobs.get('unit') == jobs.get('integration') == 'skipped'
    green = (total > 0 or python_skipped) and not failures and not bad_jobs and not unreadable

    lines = [f"### CI: {'✅ verde' if green else '❌ vermelha'}",
             f'Testes: {total} | falhas: {len(failures)} | pulados: {skipped}']
    if python_skipped:
        lines.append('Testes Python não rodaram: o PR só altera `frontend/`.')
    elif total == 0:
        lines.append('⚠️ Nenhum teste encontrado nos relatórios JUnit.')
    if unreadable:
        lines.append('⚠️ Relatórios ilegíveis: ' + ', '.join(unreadable))
    if bad_jobs:
        lines.append('Jobs com problema: ' + ', '.join(f'{n}={r}' for n, r in bad_jobs.items()))
    lines += [f'- `{one_line(name)}` → `{one_line(message)}`' for name, message in failures[:MAX_FAILURES]]
    if len(failures) > MAX_FAILURES:
        lines.append(f'… e mais {len(failures) - MAX_FAILURES} falha(s).')
    if run_url:
        lines.append(f'[Ver execução]({run_url})')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jobs', default='', help='resultado dos jobs: "a=success,b=failure"')
    parser.add_argument('--run-url', default='')
    parser.add_argument('--dir', default='test-results', help='pasta com os XML JUnit')
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.stdout.write(build_summary(args.dir, parse_jobs(args.jobs), args.run_url))
    return 0  # o status da CI é decidido pelo job `CI`; o resumo só informa


if __name__ == '__main__':
    sys.exit(main())

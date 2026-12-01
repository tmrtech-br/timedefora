"""Consulta offline e somente leitura. Nunca importa rede, cofre ou Profiles.load."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from .identity import account_id, device_id


def reference(kind, value):
    digest = hashlib.sha256((kind + ':' + value).encode('ascii')).hexdigest()[:12]
    return kind + '-' + digest


def _read(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate')
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=unique)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Referências locais de QA; não conecta nem aprova aparelhos.')
    parser.add_argument('--profiles', required=True, help='Arquivo local remoteplay_profiles.json existente')
    parser.add_argument('--evidence', help='JSON local opcional com account_id decimal, mac e duid observados na bancada')
    args = parser.parse_args(argv)
    try:
        rows = []
        for user in _read(args.profiles).values():
            account = reference('CONTA', account_id(user['id'], encoded=True))
            hosts = user.get('hosts', {})
            if not hosts:
                rows.append(account + ' SEM-REGISTRO')
            for mac in hosts:
                rows.append(account + ' ' + reference('MAC', device_id(mac)))
        if args.evidence:
            item = _read(args.evidence)
            rows.append('EVIDENCIA-NAO-APROVADA ' + ' '.join([
                reference('CONTA', account_id(item['account_id'])),
                reference('MAC', device_id(item['mac'])),
                reference('DUID', device_id(item['duid'], 'duid')),
            ]))
        # Só imprime após validar o conjunto inteiro; nomes locais não saem.
        print('\n'.join(sorted(rows)) if rows else 'SEM-REGISTROS')
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print('Referências indisponíveis: confira os arquivos locais de QA, sem copiar seu conteúdo.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

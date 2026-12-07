"""Inventário instalado no PS5 selecionado; não comprova licença ou propriedade."""
import re

from .presence import normalize_title


def query_inventory(client, duid):
    def outcome(result, codes=()):
        return {'result': result, 'codes': sorted(codes)}

    if not isinstance(duid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', duid):
        return outcome('invalid')
    matches = []
    try:
        for offset in range(0, 100, 10):
            status, body = client.cloud('GET', 'clients', params={
                'platform': 'PS5', 'includeFields': 'device,systemData', 'limit': 10, 'offset': offset})
            if status != 200:
                return outcome('unavailable')
            if not isinstance(body, dict) or not isinstance(body.get('clients'), list):
                return outcome('invalid')
            rows = body['clients']
            if len(rows) > 10 or any(not isinstance(row, dict) for row in rows):
                return outcome('invalid')
            matches.extend(row for row in rows if row.get('duid') == duid and row.get('platform') == 'PS5')
            if len(rows) < 10:
                break
        else:
            return outcome('invalid')
    except Exception:
        return outcome('unavailable')
    if len(matches) != 1:
        return outcome('invalid')
    system = matches[0].get('systemData')
    installed = system.get('installedTitles') if isinstance(system, dict) else None
    titles = installed.get('titles') if isinstance(installed, dict) else None
    if not isinstance(titles, list) or len(titles) > 10000:
        return outcome('invalid')
    codes = set()
    for title in titles:
        value = title.get('npTitleId') if isinstance(title, dict) else None
        code = normalize_title(value) if isinstance(value, str) else ''
        if not code:
            return outcome('invalid')
        codes.add(code)
    return outcome('success', codes)

"""Inventário instalado no PS5 selecionado; não comprova licença ou propriedade."""
import logging
import re

from .presence import normalize_title


log = logging.getLogger(__name__)


def query_inventory(client, duid):
    def outcome(result, codes=(), why=None, reason=None):
        if why:   # só tipo/status: nunca token, duid, vault_ref nem corpo da resposta
            log.warning('inventario_ps5 resultado=%s motivo=%s', result, why)
        return {'result': result, 'codes': sorted(codes), **({'reason': reason} if reason else {})}

    if not isinstance(duid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', duid):
        return outcome('invalid')
    matches = []
    try:
        for offset in range(0, 100, 10):
            status, body = client.cloud('GET', 'clients', params={
                'platform': 'PS5', 'includeFields': 'device,systemData', 'limit': 10, 'offset': offset})
            if status != 200:
                return outcome('unavailable', reason='sony_unavailable',
                               why='http_%s' % status if isinstance(status, int) else 'http_desconhecido')
            if not isinstance(body, dict) or not isinstance(body.get('clients'), list):
                return outcome('invalid', why='corpo_inesperado')
            rows = body['clients']
            if len(rows) > 10 or any(not isinstance(row, dict) for row in rows):
                return outcome('invalid')
            matches.extend(row for row in rows if row.get('duid') == duid and row.get('platform') == 'PS5')
            if len(rows) < 10:
                break
        else:
            return outcome('invalid')
    except Exception as error:
        from .presence_app import _Failure
        # Somente códigos conhecidos; str(error) pode conter credenciais ou dados da Sony.
        detail = error.args[0] if isinstance(error, _Failure) and error.args else None
        safe = detail if detail in ('link_expired', 'not_linked', 'account_mismatch',
            'refresh_unavailable', 'cooldown', 'local_or_transport_error') else type(error).__name__
        reason = ('link_expired' if safe in ('link_expired', 'not_linked') else
                  'link_changed' if safe == 'account_mismatch' else
                  'cooldown' if safe == 'cooldown' else 'sony_unavailable')
        return outcome('unavailable', why=safe, reason=reason)
    if len(matches) != 1:
        return outcome('invalid', why='console_nao_encontrado' if not matches else 'console_duplicado')
    system = matches[0].get('systemData')
    installed = system.get('installedTitles') if isinstance(system, dict) else None
    titles = installed.get('titles') if isinstance(installed, dict) else None
    if not isinstance(titles, list) or len(titles) > 10000:
        return outcome('invalid', why='titulos_ausentes')
    codes = set()
    for title in titles:
        value = title.get('npTitleId') if isinstance(title, dict) else None
        code = normalize_title(value) if isinstance(value, str) else ''
        if not code:
            return outcome('invalid')
        codes.add(code)
    return outcome('success', codes)


def list_cloud_clients(client):
    """Lista PS5 visíveis na API Cloud do PlayStation App; nunca infere de Remote Play."""
    def outcome(result, clients=(), why=None, reason=None):
        if why:   # só tipo/status: nunca token, duid, vault_ref nem corpo da resposta
            log.warning('clientes_cloud_ps5 resultado=%s motivo=%s', result, why)
        return {'result': result, 'clients': list(clients), **({'reason': reason} if reason else {})}

    seen = set()
    found = []
    try:
        for offset in range(0, 100, 10):
            status, body = client.cloud('GET', 'clients', params={
                'platform': 'PS5', 'includeFields': 'device', 'limit': 10, 'offset': offset})
            if status != 200:
                return outcome('unavailable', reason='sony_unavailable',
                               why='http_%s' % status if isinstance(status, int) else 'http_desconhecido')
            if not isinstance(body, dict) or not isinstance(body.get('clients'), list):
                return outcome('invalid', why='corpo_inesperado')
            rows = body['clients']
            if len(rows) > 10 or any(not isinstance(row, dict) for row in rows):
                return outcome('invalid', why='corpo_inesperado')
            for row in rows:
                if row.get('platform') != 'PS5':
                    continue
                duid = row.get('duid')
                device = row.get('device')
                if (not isinstance(duid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', duid)
                        or not isinstance(device, dict)):
                    return outcome('invalid', why='registro_invalido')
                if duid in seen:
                    return outcome('invalid', why='console_duplicado')
                seen.add(duid)
                raw_name = device.get('name')
                if not isinstance(raw_name, str):
                    return outcome('invalid', why='nome_ausente')
                name = ''.join(ch for ch in raw_name if ch.isprintable()).strip()[:80]
                features = device.get('enabledFeatures')
                if features is not None and not isinstance(features, list):
                    return outcome('invalid', why='recursos_invalidos')
                found.append({
                    'platform': 'PS5',
                    'duid': duid,
                    'name': name or 'PS5',
                    'cloud_ready': True,
                })
            if len(rows) < 10:
                break
        else:
            return outcome('invalid', why='limite_paginacao')
    except Exception as error:
        from .presence_app import _Failure
        detail = error.args[0] if isinstance(error, _Failure) and error.args else None
        safe = detail if detail in ('link_expired', 'not_linked', 'account_mismatch',
            'refresh_unavailable', 'cooldown', 'local_or_transport_error') else type(error).__name__
        reason = ('link_expired' if safe in ('link_expired', 'not_linked') else
                  'link_changed' if safe == 'account_mismatch' else
                  'cooldown' if safe == 'cooldown' else 'sony_unavailable')
        return outcome('unavailable', why=safe, reason=reason)
    return outcome('success', found)

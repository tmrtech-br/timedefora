"""Renovador independente do tráfego WebRTC e dos comandos longos do agente."""
import asyncio

import httpx

from .operational_lease import LeaseRejected

RENEW_INTERVAL_SECONDS = 10


async def refresh_once(cfg, guard, console_id, operation, *, client=None):
    grant = guard.snapshot(console_id)
    if not grant or not guard.live(console_id, grant['generation']):
        return False
    async def request(client):
        response = await client.post(cfg.api_url.rstrip('/') + '/agents/operational-leases/renew',
            headers={'Authorization': f'Bearer {cfg.agent_token}'},
            json={**{k: grant[k] for k in ('generation', 'console_id', 'binding')}, 'operation': operation})
        if response.status_code != 200:
            return False
        renewed = response.json()['operational_lease']
        return guard.renew(renewed)
    try:
        if client is not None:
            return await request(client)
        # TLS/proxy setup can block for hundreds of ms on Windows.
        # Keep HTTPX's verification and environment defaults, off the session loop.
        owned = await asyncio.to_thread(httpx.AsyncClient, timeout=3)
        async with owned:
            return await request(owned)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, LeaseRejected):
        # Não antecipar revogação por falha transitória; o TTL confirmado continua valendo.
        return False

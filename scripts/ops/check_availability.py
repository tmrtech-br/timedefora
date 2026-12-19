"""Verifica os endpoints públicos sem depender do notebook de produção."""
import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ENDPOINTS = (
    ("API", "https://api.timedefora.com.br/health", True),
    ("site", "https://timedefora.com.br/", False),
)


def check_once(name, url, is_health):
    try:
        request = Request(url, headers={"User-Agent": "TimeDeFora-availability-monitor/1.0", "Cache-Control": "no-cache"})
        with urlopen(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                raise ValueError(f"HTTP {response.status}")
            if is_health:
                data = json.load(response)
                if not isinstance(data, dict) or data.get("status") != "ok" or data.get("database") is not True:
                    raise ValueError("health indica serviço degradado")
        print(f"{name}: disponível")
        return True
    except (HTTPError, URLError, OSError, ValueError, TimeoutError) as exc:
        print(f"{name}: indisponível ({type(exc).__name__})", file=sys.stderr)
        return False


def check(name, url, is_health):
    for attempt in range(3):
        if check_once(name, url, is_health):
            return True
        if attempt < 2:
            time.sleep(10)
    return False


def main():
    results = [check(*endpoint) for endpoint in ENDPOINTS]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""Quick connectivity check for Telegram Bot API and Clash Royale API."""
from __future__ import annotations

import json
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path


def force_ipv4() -> None:
    orig = socket.getaddrinfo

    def ipv4_only(*args, **kwargs):
        return [r for r in orig(*args, **kwargs) if r[0] == socket.AF_INET]

    socket.getaddrinfo = ipv4_only


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        env[key.strip()] = val.strip().strip('"').strip("'")
    return env


def main() -> int:
    force_ipv4()
    env = load_env(Path(".env"))
    ok = True

    try:
        ip = urllib.request.urlopen("https://api.ipify.org", timeout=10).read().decode().strip()
        print(f"External IPv4: {ip}")
    except Exception as exc:
        print(f"External IPv4 check failed: {exc}")

    tg_token = env.get("TELEGRAM_BOT_TOKEN", "")
    if not tg_token:
        print("Telegram Bot API: MISSING TELEGRAM_BOT_TOKEN in .env")
        ok = False
    else:
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{tg_token}/getMe", timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            res = data.get("result", {})
            print(f"Telegram Bot API: OK (@{res.get('username')} | {res.get('first_name')})")
        except Exception as exc:
            print(f"Telegram Bot API: ERROR ({exc})")
            ok = False

    cr_token = env.get("CR_API_TOKEN", "")
    cr_base = env.get("CR_API_BASE_URL", "https://api.clashroyale.com/v1").rstrip("/")
    if not cr_token:
        print("Clash Royale API: MISSING CR_API_TOKEN in .env")
        ok = False
    else:
        req = urllib.request.Request(
            f"{cr_base}/cards?limit=3",
            headers={"Authorization": f"Bearer {cr_token}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = data.get("items", [])
            sample = ", ".join(c.get("name", "?") for c in items[:3])
            print(f"Clash Royale API: OK (cards sample: {sample})")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            print(f"Clash Royale API: HTTP {exc.code} — {body[:300]}")
            ok = False
        except Exception as exc:
            print(f"Clash Royale API: ERROR ({exc})")
            ok = False

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

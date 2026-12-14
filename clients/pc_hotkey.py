"""Minimal open-source PC / Emulator 1-click screenshot client for Clash Royale Deck Open.

Usage:
    pip install pillow httpx keyboard
    python clients/pc_hotkey.py --url "http://127.0.0.1:8080/api/v1/lookup?token=YOUR_TOKEN&format=text" --hotkey f8
"""
from __future__ import annotations

import argparse
import io
import sys
import time

import httpx
from PIL import ImageGrab


def capture_and_send(url: str) -> None:
    t0 = time.perf_counter()
    img = ImageGrab.grab()
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    payload = buf.getvalue()

    try:
        resp = httpx.post(
            url,
            content=payload,
            headers={"Content-Type": "image/jpeg"},
            timeout=15.0,
        )
        dt = time.perf_counter() - t0
        print(f"\n[{dt:.2f}s | HTTP {resp.status_code}]\n{resp.text}\n")
    except Exception as exc:
        print(f"\n[ERROR] {exc}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="1-hotkey screenshot sender for PC / Android emulators")
    parser.add_argument("--url", required=True, help="Personal lookup URL from /setup in @open_deck_bot")
    parser.add_argument("--hotkey", default="f8", help="Global hotkey to trigger lookup (default: f8)")
    parser.add_argument("--once", action="store_true", help="Capture once immediately and exit")
    args = parser.parse_args()

    if args.once:
        capture_and_send(args.url)
        return 0

    try:
        import keyboard
    except ImportError:
        print("Install `keyboard` (`pip install keyboard`) to use global hotkeys, or pass --once.")
        return 1

    print(f"Clash Royale Deck Open PC Client ready! Press [{args.hotkey.upper()}] in battle. Ctrl+C to exit.")
    keyboard.add_hotkey(args.hotkey, lambda: capture_and_send(args.url))
    try:
        keyboard.wait()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Diagnostic test for OCR + lookup on real screenshots."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings
from app.cr_api import ClashRoyaleClient
from app.db import Database
from app.lookup_service import LookupService
from app.ocr_engine import OCREngine, _crop_region, _decode_image


async def main() -> None:
    imgs = [Path(p) for p in sys.argv[1:]]
    ocr = OCREngine("rapidocr")
    await ocr.warmup()
    db = Database(settings.database_path)
    await db.init()
    cr = ClashRoyaleClient(settings.cr_api_token, settings.cr_api_base_url)
    await cr.load_cards_catalog()
    lookup = LookupService(cr, db)

    try:
        for p in imgs:
            raw = p.read_bytes()
            img = _decode_image(raw)
            print(f"\n=== {p.name} shape={img.shape} ===", flush=True)
            res = await ocr.extract_opponent(raw)
            print("Current OCR:", res, flush=True)

            tight = _crop_region(img, 0.06, 0.045, 0.72, 0.135)
            r_raw, _ = ocr._get_rapid_ocr()(tight)
            print("Tight crop raw:", [(t, round(s, 3)) for _, t, s in (r_raw or [])], flush=True)

            if res.player_name or res.clan_name:
                try:
                    pred = await lookup.lookup(res.to_lookup_query())
                    if pred:
                        print(f"LOOKUP FOUND: {pred.player_name} ({pred.player_tag}) clan={pred.clan_name} avg={pred.avg_elixir}", flush=True)
                        print(pred.format_notification_text(), flush=True)
                    else:
                        print("LOOKUP: None", flush=True)
                except Exception as exc:
                    print("LOOKUP EXC:", repr(exc), flush=True)
    finally:
        await cr.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())

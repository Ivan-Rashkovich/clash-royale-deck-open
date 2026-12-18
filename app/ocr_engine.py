"""Modular multi-script OCR engine (PP-OCRv5 ONNX: Latin/Chinese/Japanese + Cyrillic + Korean)."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import cv2
import httpx
import numpy as np
from PIL import Image

from app.lookup_service import LookupQuery

logger = logging.getLogger(__name__)

# Hard safety limits against image decompression bombs & CPU exhaustion
MAX_IMAGE_SIDE = 4500
MAX_IMAGE_PIXELS = 16_000_000
ALLOWED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "MPO", "GIF", "TIFF"}
MAX_OCR_TEXT_LEN = 64
_CONTROL_OR_BIDI_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")

# UI noise strings commonly found near the top of Clash Royale screens
UI_NOISE_PATTERNS = (
    re.compile(r"^\d{1,2}:\d{2}$"),  # match timer 2:58, 3:00
    re.compile(r"^[x×]\s*[123]$", re.IGNORECASE),  # elixir multiplier x2, x3
    re.compile(r"^\d{1,2}$"),  # single/two digit crown or tower level (11, 14, 15)
    re.compile(r"^\d{4}$"),  # tower HP (3052, 3668, 4032, etc.)
    re.compile(
        r"^(vs|time left|overtime|sudden death|время|доп\.?\s*время|осталось)$",
        re.IGNORECASE,
    ),
    re.compile(r"^(5g|4g|lte|wi-?fi|\d{1,3}%)$", re.IGNORECASE),  # phone status bar
    # Filter out text from our own floating PiP overlay & iOS Game Mode top banner
    re.compile(
        r".*(cr\s*deck\s*open|окошко|подключено|вещание|захват|не\s+найден|пока\s+нет\s+в\s+базе|эл\.|игрово[йе]?|game\s*mode).*",
        re.IGNORECASE,
    ),
)

# Multi-language "No Clan" labels + common Latin OCR lookalikes of Russian "Не в клане"
NO_CLAN_PATTERNS = (
    re.compile(r"^no\s*clan$", re.IGNORECASE),
    re.compile(r"^не\s*в\s*клане$", re.IGNORECASE),
    re.compile(r"^[hn]e\s*[bv8]\s*k[ln]a[hn]e$", re.IGNORECASE),
    re.compile(r"^he\s*b\s*k\w{2,5}e$", re.IGNORECASE),
    re.compile(r"^sem\s*cl[aã]$", re.IGNORECASE),
    re.compile(r"^sin\s*clan$", re.IGNORECASE),
    re.compile(r"^sans\s*clan$", re.IGNORECASE),
    re.compile(r"^kein\s*clan$", re.IGNORECASE),
    re.compile(r"^nessun\s*clan$", re.IGNORECASE),
    re.compile(r"^클랜\s*없음$"),
    re.compile(r"^クランなし$"),
    re.compile(r"^无部落$"),
)


@dataclass
class OCRResult:
    player_name: str | None = None
    clan_name: str | None = None
    trophies: int | None = None
    is_clanless: bool = False
    confidence: float = 0.0
    raw_lines: list[str] = field(default_factory=list)
    provider: str = "ppocrv5"
    alt_results: list[OCRResult] = field(default_factory=list)

    def to_lookup_query(self) -> LookupQuery:
        return LookupQuery(
            player_name=self.player_name,
            clan_name=None if self.is_clanless else self.clan_name,
            trophies=self.trophies,
            is_clanless=self.is_clanless,
        )

    def all_lookup_queries(self) -> list[LookupQuery]:
        queries = [self.to_lookup_query()]
        seen = {(self.player_name, self.clan_name, self.is_clanless)}
        for alt in self.alt_results:
            key = (alt.player_name, alt.clan_name, alt.is_clanless)
            if key not in seen and (alt.player_name or alt.clan_name):
                seen.add(key)
                queries.append(alt.to_lookup_query())
        return queries


def _is_ui_noise(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    for pat in UI_NOISE_PATTERNS:
        if pat.match(s):
            return True
    return False


def _is_no_clan_label(text: str) -> bool:
    s = " ".join(text.strip().split())
    for pat in NO_CLAN_PATTERNS:
        if pat.match(s):
            return True
    return False


def _sanitize_ocr_text(text: str) -> str:
    cleaned = _CONTROL_OR_BIDI_RE.sub("", text).strip()
    return cleaned[:MAX_OCR_TEXT_LEN]


def _decode_image(image_bytes: bytes) -> np.ndarray:
    # Inspect image header with Pillow BEFORE pixel allocation to block PNG/JPEG decompression bombs.
    old_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(image_bytes)) as pil_img:
            fmt = (pil_img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise ValueError("Неподдерживаемый формат изображения")
            w, h = pil_img.size
            if w < 16 or h < 16:
                raise ValueError("Слишком маленькое изображение")
            if w > MAX_IMAGE_SIDE or h > MAX_IMAGE_SIDE or (w * h) > MAX_IMAGE_PIXELS:
                raise ValueError("Слишком большое разрешение изображения")
    except Image.DecompressionBombError as exc:
        raise ValueError("Слишком большое разрешение изображения") from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Файл не является корректным изображением") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_max

    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Не удалось декодировать изображение")

    # Downscale oversized screenshots gently to protect CPU while keeping HUD text sharp
    h, w = img.shape[:2]
    max_side = max(h, w)
    if max_side > 2400:
        scale = 2400.0 / max_side
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return img


def _crop_region(
    img: np.ndarray,
    x0_frac: float,
    y0_frac: float,
    x1_frac: float,
    y1_frac: float,
) -> np.ndarray:
    h, w = img.shape[:2]
    x0 = max(0, int(w * x0_frac))
    y0 = max(0, int(h * y0_frac))
    x1 = min(w, int(w * x1_frac))
    y1 = min(h, int(h * y1_frac))
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return img
    ch, cw = crop.shape[:2]
    if cw < 750:
        scale = min(2.5, 900.0 / max(1, cw))
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return crop


def _parse_rapidocr_v3(
    result: Any,
    crop_width: int = 0,
    crop_height: int = 0,
    is_hud_crop: bool = False,
    provider: str = "ppocrv5",
) -> OCRResult:
    """Parse rapidocr v3 RapidOCROutput (.boxes, .txts, .scores) into full horizontal lines -> name & clan."""
    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if boxes is None or not txts:
        return OCRResult(provider=provider)

    # Extract each detected box with its vertical center, height, left x, text, score
    raw_items: list[tuple[float, float, float, str, float]] = []
    for box, raw_text, score in zip(boxes, txts, scores):
        text = str(raw_text).strip()
        if not text:
            continue
        ys = [float(pt[1]) for pt in box]
        xs = [float(pt[0]) for pt in box]
        min_y, max_y = min(ys), max(ys)
        min_x = min(xs)
        center_y = (min_y + max_y) / 2.0
        box_h = max(10.0, max_y - min_y)
        # Ignore isolated 1-2 char crown/level artifacts far on the right side of the crop
        if crop_width > 0 and len(text) <= 2 and min_x > crop_width * 0.72:
            continue
        raw_items.append((center_y, min_x, box_h, text, float(score)))

    if not raw_items:
        return OCRResult(provider=provider)

    # Group boxes sharing the same horizontal row (within ~0.6 * box height) and join left-to-right
    raw_items.sort(key=lambda e: (e[0], e[1]))
    grouped_rows: list[list[tuple[float, float, float, str, float]]] = []
    for item in raw_items:
        placed = False
        for row in grouped_rows:
            row_y = sum(x[0] for x in row) / len(row)
            row_h = max(x[2] for x in row)
            if abs(item[0] - row_y) <= max(14.0, row_h * 0.6):
                row.append(item)
                placed = True
                break
        if not placed:
            grouped_rows.append([item])

    # Sort rows top-to-bottom and merge each row's words left-to-right
    grouped_rows.sort(key=lambda r: sum(x[0] for x in r) / len(r))
    merged_lines: list[tuple[float, float, str, float]] = []
    for row in grouped_rows:
        row.sort(key=lambda x: x[1])
        row_y = sum(x[0] for x in row) / len(row)
        row_x = row[0][1]
        row_text = " ".join(x[3] for x in row)
        row_score = sum(x[4] for x in row) / len(row)
        merged_lines.append((row_y, row_x, row_text, row_score))

    raw_lines = [line[2] for line in merged_lines]
    is_clanless = False
    candidates: list[tuple[float, float, str, float]] = []

    for row_y, min_x, text, score in merged_lines:
        if _is_no_clan_label(text):
            is_clanless = True
            continue
        if _is_ui_noise(text):
            continue
        candidates.append((row_y, min_x, text, score))

    player_name: str | None = None
    clan_name: str | None = None

    if len(candidates) == 1:
        row_y, _, text, _ = candidates[0]
        # Inside the tight HUD crop, nickname sits in the upper ~42% and clan sits below ~43%.
        # If nickname was missed (e.g. unreadable script) and only the lower clan row was read,
        # do NOT mistake the clan name for a player nickname!
        if is_hud_crop and crop_height > 0 and not is_clanless and (row_y / crop_height) >= 0.43:
            clan_name = text
        else:
            player_name = text
    elif len(candidates) >= 2:
        player_name = candidates[0][2]
        player_x = candidates[0][1]
        if not is_clanless:
            for _, cx, ctext, _ in candidates[1:]:
                if len(ctext) < 2:
                    continue
                if crop_width > 0 and abs(cx - player_x) > crop_width * 0.35:
                    continue
                clan_name = ctext
                break

    avg_conf = (
        sum(c[3] for c in candidates[:2]) / len(candidates[:2])
        if candidates
        else 0.0
    )

    return OCRResult(
        player_name=_sanitize_ocr_text(player_name) if player_name else None,
        clan_name=_sanitize_ocr_text(clan_name) if clan_name else None,
        trophies=None,
        is_clanless=is_clanless,
        confidence=avg_conf,
        raw_lines=[_sanitize_ocr_text(x) for x in raw_lines[:10]],
        provider=provider,
    )


def _is_clean_ascii_or_cjk(text: str | None) -> bool:
    """True when text looks cleanly read in ASCII or CJK with high confidence."""
    if not text:
        return False
    return all(ord(ch) < 128 or 0x3000 <= ord(ch) <= 0x9FFF for ch in text)


class OCREngine:
    def __init__(
        self,
        provider: str = "rapidocr",
        vision_base_url: str = "",
        vision_api_key: str = "",
        vision_model: str = "",
    ) -> None:
        self.provider = provider.lower().strip()
        self.vision_base_url = vision_base_url.rstrip("/")
        self.vision_api_key = vision_api_key
        self.vision_model = vision_model
        self._ocr_ch: Any = None
        self._ocr_eslav: Any = None
        self._ocr_korean: Any = None
        self._ocr_arabic: Any = None

    def _build_v5(self, lang_name: str) -> Any:
        from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR

        lang_enum = getattr(LangRec, lang_name)
        return RapidOCR(
            params={
                "Det.engine_type": EngineType.ONNXRUNTIME,
                "Det.ocr_version": OCRVersion.PPOCRV5,
                "Det.model_type": ModelType.MOBILE,
                "Rec.engine_type": EngineType.ONNXRUNTIME,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.model_type": ModelType.MOBILE,
                "Rec.lang_type": lang_enum,
                "Global.use_cls": False,
            }
        )

    def _get_ch(self) -> Any:
        if self._ocr_ch is None:
            self._ocr_ch = self._build_v5("CH")
            logger.info("Initialized PP-OCRv5 CH/JP/EN engine")
        return self._ocr_ch

    def _get_eslav(self) -> Any:
        if self._ocr_eslav is None:
            self._ocr_eslav = self._build_v5("ESLAV")
            logger.info("Initialized PP-OCRv5 ESLAV (Cyrillic) engine")
        return self._ocr_eslav

    def _get_korean(self) -> Any:
        if self._ocr_korean is None:
            self._ocr_korean = self._build_v5("KOREAN")
            logger.info("Initialized PP-OCRv5 KOREAN engine")
        return self._ocr_korean

    def _get_arabic(self) -> Any:
        if self._ocr_arabic is None:
            self._ocr_arabic = self._build_v5("ARABIC")
            logger.info("Initialized PP-OCRv5 ARABIC engine")
        return self._ocr_arabic

    async def warmup(self) -> None:
        """Pre-load PP-OCRv5 ONNX models at startup so the first user request is instant."""
        if self.provider in ("rapidocr", "hybrid"):
            await asyncio.to_thread(self._warmup_sync)

    def _warmup_sync(self) -> None:
        # Run a tiny dummy inference with text so both det + rec ONNX sessions initialize at startup
        dummy = np.full((64, 160, 3), 255, dtype=np.uint8)
        cv2.putText(dummy, "TEST", (10, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
        for getter in (self._get_ch, self._get_eslav, self._get_korean, self._get_arabic):
            try:
                getter()(dummy)
            except Exception as exc:
                logger.warning("Warmup failed for %s: %s", getter.__name__, exc)

    async def extract_opponent(self, image_bytes: bytes, *, pre_cropped_hud: bool = False) -> OCRResult:
        if self.provider == "vision_llm" and self._vision_enabled:
            return await self._extract_with_vision_llm(image_bytes)

        local_res = await asyncio.to_thread(
            self._extract_local_sync, image_bytes, pre_cropped_hud
        )

        if (
            self.provider == "hybrid"
            and self._vision_enabled
            and (not local_res.player_name or local_res.confidence < 0.72)
        ):
            logger.info(
                "Local OCR low confidence (%.2f, name=%s); escalating to Vision LLM",
                local_res.confidence,
                local_res.player_name,
            )
            try:
                return await self._extract_with_vision_llm(image_bytes)
            except Exception as exc:
                logger.warning("Vision LLM fallback failed: %s", exc)

        return local_res

    def _extract_local_sync(self, image_bytes: bytes, pre_cropped_hud: bool = False) -> OCRResult:
        img = _decode_image(image_bytes)
        h, w = img.shape[:2]
        aspect = h / max(1, w)
        top_y0 = 0.045 if aspect > 1.85 else 0.01

        if pre_cropped_hud:
            # Native ReplayKit/Android/PC client already cropped the top-left opponent HUD (~10KB JPEG)
            hud_crop = img
            if w < 750:
                scale = min(2.5, 900.0 / max(1, w))
                hud_crop = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        else:
            # Full screenshot: crop tight top-left opponent HUD (calibrated on iPhone/Android battle screens)
            hud_crop = _crop_region(img, 0.065, top_y0, 0.52, 0.140)
        ocr_ch = self._get_ch()
        ch_h, ch_w = hud_crop.shape[:2]

        # Pass 1: PP-OCRv5 CH/JP/EN on HUD crop
        res = _parse_rapidocr_v3(
            ocr_ch(hud_crop),
            crop_width=ch_w,
            crop_height=ch_h,
            is_hud_crop=True,
            provider="ppocrv5_ch",
        )

        # Pass 2: Max(R,G,B) luminance boost if clan or name missed (helps pink Pass Royale names / dim arena)
        if not res.player_name or (not res.clan_name and not res.is_clanless):
            b, g, r = cv2.split(hud_crop)
            bright_rgb = cv2.cvtColor(np.maximum(np.maximum(r, g), b), cv2.COLOR_GRAY2BGR)
            res_boost = _parse_rapidocr_v3(
                ocr_ch(bright_rgb),
                crop_width=ch_w,
                crop_height=ch_h,
                is_hud_crop=True,
                provider="ppocrv5_ch_boost",
            )
            if (res_boost.player_name and res_boost.clan_name and not (res.player_name and res.clan_name)) or (
                res_boost.player_name and not res.player_name
            ):
                res = res_boost

        # Pass 3: Wider banner fallback if nothing detected in HUD crop (full screenshots only)
        is_hud = True
        if not pre_cropped_hud and not res.player_name and not res.clan_name:
            wide_crop = _crop_region(img, 0.0, top_y0, 0.90, 0.28)
            res_wide = _parse_rapidocr_v3(
                ocr_ch(wide_crop),
                crop_width=wide_crop.shape[1],
                crop_height=wide_crop.shape[0],
                is_hud_crop=False,
                provider="ppocrv5_wide",
            )
            if res_wide.player_name:
                res = res_wide
                hud_crop = wide_crop
                is_hud = False

        # Pass 4: Multi-script alternatives (Cyrillic + Korean + Arabic) when either line is missing
        # or confidence isn't crystal-clear ASCII!
        needs_alt_scripts = (
            not res.is_clanless
            and (
                not res.player_name
                or not res.clan_name
                or res.confidence < 0.94
                or not _is_clean_ascii_or_cjk(res.player_name)
                or not _is_clean_ascii_or_cjk(res.clan_name)
            )
        )
        if needs_alt_scripts:
            alts: list[OCRResult] = []
            cur_h, cur_w = hud_crop.shape[:2]
            for name_tag, getter in (
                ("ppocrv5_eslav", self._get_eslav),
                ("ppocrv5_korean", self._get_korean),
                ("ppocrv5_arabic", self._get_arabic),
            ):
                try:
                    alt = _parse_rapidocr_v3(
                        getter()(hud_crop),
                        crop_width=cur_w,
                        crop_height=cur_h,
                        is_hud_crop=is_hud,
                        provider=name_tag,
                    )
                    if alt.is_clanless:
                        res.is_clanless = True
                        res.clan_name = None
                    if alt.player_name or alt.clan_name:
                        alts.append(alt)
                except Exception as exc:
                    logger.debug("Alt OCR %s failed: %s", name_tag, exc)

            # Promote Cyrillic/Korean/Arabic reading if it recovered a missing line (e.g. Arabic name + English clan)
            # OR has native script characters with strong confidence!
            for alt in alts:
                has_native = bool(
                    re.search(
                        r"[\u0400-\u04FF\uAC00-\uD7AF\u0600-\u06FF]",
                        (alt.player_name or "") + (alt.clan_name or ""),
                    )
                )
                recovered_both = bool(
                    alt.player_name
                    and alt.clan_name
                    and not (res.player_name and res.clan_name)
                )
                if recovered_both or (has_native and alt.confidence >= res.confidence - 0.05):
                    res.alt_results.append(
                        OCRResult(
                            player_name=res.player_name,
                            clan_name=res.clan_name,
                            is_clanless=res.is_clanless,
                            confidence=res.confidence,
                            raw_lines=res.raw_lines,
                            provider=res.provider,
                        )
                    )
                    res.player_name = alt.player_name or res.player_name
                    if not res.is_clanless:
                        res.clan_name = alt.clan_name or res.clan_name
                    res.confidence = alt.confidence
                    res.provider = alt.provider
                    break
            else:
                res.alt_results.extend(alts)

        return res

    @property
    def _vision_enabled(self) -> bool:
        return bool(self.vision_base_url and self.vision_model)

    async def _extract_with_vision_llm(self, image_bytes: bytes) -> OCRResult:
        """Optional OpenAI-compatible Vision LLM fallback (Ollama qwen2.5vl, OpenRouter, Gemini, etc.)."""
        img = _decode_image(image_bytes)
        crop = _crop_region(img, 0.0, 0.0, 1.0, 0.42)
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        b64 = base64.b64encode(buf.tobytes() if ok else image_bytes).decode("ascii")

        prompt = (
            "You see the top part of a Clash Royale screenshot. "
            "Extract ONLY the opponent's info (shown in the top-left or top banner). "
            "Preserve exact characters including Korean, Japanese, Chinese, Cyrillic, and special Unicode symbols. "
            'Return strict JSON: {"player_name": string|null, "clan_name": string|null, "trophies": integer|null}.'
        )
        headers = {"Content-Type": "application/json"}
        if self.vision_api_key:
            headers["Authorization"] = f"Bearer {self.vision_api_key}"

        payload = {
            "model": self.vision_model,
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                        },
                    ],
                }
            ],
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{self.vision_base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]

        m = re.search(r"\{.*\}", content, re.DOTALL)
        if not m:
            return OCRResult(provider="vision_llm", raw_lines=[content])

        data = json.loads(m.group(0))
        trophies = data.get("trophies")
        return OCRResult(
            player_name=data.get("player_name") or None,
            clan_name=data.get("clan_name") or None,
            trophies=int(trophies) if isinstance(trophies, int) else None,
            confidence=0.95,
            raw_lines=[content],
            provider="vision_llm",
        )

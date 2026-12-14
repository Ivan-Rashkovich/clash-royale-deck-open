"""Render a clean high-contrast PNG card grid for a predicted Clash Royale deck."""
from __future__ import annotations

import asyncio
import io
import logging
import unicodedata
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from app.cr_api import ClashRoyaleClient
from app.deck_analyzer import CardInfo, DeckPrediction

logger = logging.getLogger(__name__)

FONT_CANDIDATES_BOLD = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
)

FONT_CANDIDATES_REG = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
)


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: Iterable[str] = FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES_REG
    # Prefer bold file specifically when bold=True
    if bold:
        candidates = (
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _sanitize_for_pillow(text: str) -> str:
    """Remove unsupported emoji/variation selectors that render as □ tofu boxes in TTF fonts."""
    out = []
    for ch in text:
        cp = ord(ch)
        if cp > 0xFFFF or 0xFE00 <= cp <= 0xFE0F or 0x2600 <= cp <= 0x27BF:
            out.append(" ")
            continue
        if unicodedata.category(ch) in ("So", "Cf", "Cs"):
            out.append(" ")
            continue
        out.append(ch)
    return " ".join("".join(out).split()) or text


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


async def render_deck_image(
    prediction: DeckPrediction,
    cr: ClashRoyaleClient,
) -> bytes:
    """Download/load cached card art and render a crisp PNG deck card image."""
    all_cards: list[CardInfo] = list(prediction.cards[:8])
    if prediction.tower_troop:
        all_cards.append(prediction.tower_troop)

    icon_paths = await asyncio.gather(
        *(
            cr.ensure_card_icon(c.id, c.active_icon_url, variant=c.icon_variant)
            for c in all_cards
        )
    )
    icons_map: dict[tuple[int, str], Path | None] = {
        (c.id, c.icon_variant): p for c, p in zip(all_cards, icon_paths)
    }

    return await asyncio.to_thread(_draw_deck_sync, prediction, icons_map)


def _draw_deck_sync(
    prediction: DeckPrediction,
    icons_map: dict[tuple[int, str], Path | None],
) -> bytes:
    width, height = 960, 620
    bg_color = (14, 17, 23)
    panel_color = (24, 29, 40)
    panel_border = (46, 56, 76)
    evo_border = (196, 86, 255)
    hero_border = (242, 184, 52)
    text_primary = (245, 247, 250)
    text_secondary = (160, 170, 188)
    elixir_bg = (168, 45, 224)

    img = Image.new("RGBA", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    font_title = _load_font(30, bold=True)
    font_sub = _load_font(19, bold=False)
    font_badge = _load_font(20, bold=True)
    font_card = _load_font(16, bold=True)
    font_small = _load_font(15, bold=False)

    # Top Header Panel
    draw.rounded_rectangle(
        (24, 20, width - 24, 108),
        radius=16,
        fill=panel_color,
        outline=panel_border,
        width=2,
    )

    title_text = _truncate(_sanitize_for_pillow(prediction.player_name), 26)
    draw.text((44, 32), title_text, font=font_title, fill=text_primary)

    clan_clean = _sanitize_for_pillow(prediction.clan_name) if prediction.clan_name else ""
    clan_part = f" • {clan_clean}" if clan_clean else ""
    sub_text = _truncate(
        f"{prediction.player_tag}{clan_part} • {prediction.trophies} кубков",
        56,
    )
    draw.text((44, 71), sub_text, font=font_sub, fill=text_secondary)

    # Average Elixir Pill on top right
    pill_w, pill_h = 152, 48
    pill_x0 = width - 44 - pill_w
    pill_y0 = 40
    draw.rounded_rectangle(
        (pill_x0, pill_y0, pill_x0 + pill_w, pill_y0 + pill_h),
        radius=24,
        fill=elixir_bg,
    )
    elixir_label = f"{prediction.avg_elixir:.1f} эликс."
    bbox = draw.textbbox((0, 0), elixir_label, font=font_badge)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(
        (pill_x0 + (pill_w - tw) // 2, pill_y0 + (pill_h - th) // 2 - 2),
        elixir_label,
        font=font_badge,
        fill=(255, 255, 255),
    )

    # Main 2x4 Deck Grid (left side) + Tower Troop panel (right side)
    grid_x = 24
    grid_y = 128
    slot_w = 172
    slot_h = 204
    gap_x = 14
    gap_y = 16

    for idx, card in enumerate(prediction.cards[:8]):
        row = idx // 4
        col = idx % 4
        x0 = grid_x + col * (slot_w + gap_x)
        y0 = grid_y + row * (slot_h + gap_y)
        x1 = x0 + slot_w
        y1 = y0 + slot_h

        if card.is_hero:
            border, border_w = hero_border, 3
        elif card.is_evo:
            border, border_w = evo_border, 3
        else:
            border, border_w = panel_border, 2
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=14,
            fill=panel_color,
            outline=border,
            width=border_w,
        )

        # Card artwork
        icon_path = icons_map.get((card.id, card.icon_variant))
        if icon_path and icon_path.exists():
            try:
                with Image.open(icon_path) as raw_icon:
                    icon = raw_icon.convert("RGBA")
                    icon.thumbnail((slot_w - 22, 148), Image.Resampling.LANCZOS)
                    ix = x0 + (slot_w - icon.width) // 2
                    iy = y0 + 10 + (148 - icon.height) // 2
                    img.alpha_composite(icon, (ix, iy))
            except Exception as exc:
                logger.debug("Could not composite icon %s: %s", icon_path, exc)

        # EVO / HERO badge
        if card.is_hero:
            draw.rounded_rectangle(
                (x0 + 10, y0 + 10, x0 + 70, y0 + 34),
                radius=8,
                fill=hero_border,
            )
            draw.text((x0 + 17, y0 + 13), "HERO", font=font_small, fill=(18, 18, 22))
        elif card.is_evo:
            draw.rounded_rectangle(
                (x0 + 10, y0 + 10, x0 + 62, y0 + 34),
                radius=8,
                fill=evo_border,
            )
            draw.text((x0 + 18, y0 + 13), "EVO", font=font_small, fill=(255, 255, 255))

        # Elixir badge (top right of card slot)
        if card.elixir is not None:
            ex0, ey0 = x1 - 36, y0 + 10
            draw.ellipse((ex0, ey0, ex0 + 26, ey0 + 26), fill=elixir_bg)
            eb = draw.textbbox((0, 0), str(card.elixir), font=font_small)
            ew, eh = eb[2] - eb[0], eb[3] - eb[1]
            draw.text(
                (ex0 + (26 - ew) // 2, ey0 + (26 - eh) // 2 - 1),
                str(card.elixir),
                font=font_small,
                fill=(255, 255, 255),
            )

        # Card name label centered at bottom
        cname = _truncate(card.ru_name, 16)
        cb = draw.textbbox((0, 0), cname, font=font_card)
        cw = cb[2] - cb[0]
        draw.text(
            (x0 + (slot_w - cw) // 2, y1 - 32),
            cname,
            font=font_card,
            fill=text_primary,
        )

    # Right side panel: Tower Troop & Match Info
    side_x0 = grid_x + 4 * (slot_w + gap_x) + 4
    side_x1 = width - 24
    side_y0 = grid_y
    side_y1 = grid_y + 2 * slot_h + gap_y
    draw.rounded_rectangle(
        (side_x0, side_y0, side_x1, side_y1),
        radius=16,
        fill=panel_color,
        outline=panel_border,
        width=2,
    )

    side_w = side_x1 - side_x0
    hdr = "БАШНЯ"
    hb = draw.textbbox((0, 0), hdr, font=font_small)
    draw.text(
        (side_x0 + (side_w - (hb[2] - hb[0])) // 2, side_y0 + 18),
        hdr,
        font=font_small,
        fill=text_secondary,
    )

    if prediction.tower_troop:
        t = prediction.tower_troop
        t_path = icons_map.get((t.id, t.icon_variant))
        if t_path and t_path.exists():
            try:
                with Image.open(t_path) as raw_icon:
                    icon = raw_icon.convert("RGBA")
                    icon.thumbnail((side_w - 28, 150), Image.Resampling.LANCZOS)
                    ix = side_x0 + (side_w - icon.width) // 2
                    iy = side_y0 + 52 + (150 - icon.height) // 2
                    img.alpha_composite(icon, (ix, iy))
            except Exception:
                pass
        tname = _truncate(t.ru_name, 16)
        tb = draw.textbbox((0, 0), tname, font=font_card)
        draw.text(
            (side_x0 + (side_w - (tb[2] - tb[0])) // 2, side_y0 + 214),
            tname,
            font=font_card,
            fill=text_primary,
        )
    else:
        tname = "Стандарт"
        tb = draw.textbbox((0, 0), tname, font=font_card)
        draw.text(
            (side_x0 + (side_w - (tb[2] - tb[0])) // 2, side_y0 + 120),
            tname,
            font=font_card,
            fill=text_secondary,
        )

    # Stats inside right side panel
    draw.line(
        (side_x0 + 16, side_y0 + 258, side_x1 - 16, side_y0 + 258),
        fill=panel_border,
        width=1,
    )
    info_lines = [
        ("Игры:", f"{prediction.games_with_deck}" if prediction.games_with_deck else "профиль"),
        ("Счёт:", f"{prediction.wins}W - {prediction.losses}L" if prediction.games_with_deck else "—"),
        ("Бой:", _truncate(prediction.last_played_ago, 14)),
    ]
    cur_y = side_y0 + 276
    for k, v in info_lines:
        draw.text((side_x0 + 16, cur_y), k, font=font_small, fill=text_secondary)
        draw.text((side_x0 + 16, cur_y + 18), v, font=font_card, fill=text_primary)
        cur_y += 46

    # Footer
    footer_left = "Clash Royale Deck Open • Бесплатный open-source бот (@open_deck_bot)"
    draw.text((28, height - 38), footer_left, font=font_small, fill=text_secondary)

    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


async def render_overlay_deck_image(
    prediction: DeckPrediction,
    cr: ClashRoyaleClient,
) -> Image.Image:
    """Render a crisp 16:9 (960x540) high-visibility deck card for native iOS PiP / Android / PC overlays."""
    all_cards: list[CardInfo] = list(prediction.cards[:8])
    if prediction.tower_troop:
        all_cards.append(prediction.tower_troop)

    icon_paths = await asyncio.gather(
        *(
            cr.ensure_card_icon(c.id, c.active_icon_url, variant=c.icon_variant)
            for c in all_cards
        )
    )
    icons_map: dict[tuple[int, str], Path | None] = {
        (c.id, c.icon_variant): p for c, p in zip(all_cards, icon_paths)
    }
    return await asyncio.to_thread(_draw_overlay_deck_sync, prediction, icons_map)


def _draw_overlay_deck_sync(
    prediction: DeckPrediction,
    icons_map: dict[tuple[int, str], Path | None],
) -> Image.Image:
    width, height = 960, 540
    bg_color = (10, 12, 18)
    panel_color = (22, 27, 38)
    panel_border = (52, 64, 88)
    evo_border = (206, 92, 255)
    hero_border = (248, 192, 54)
    text_primary = (250, 252, 255)
    text_secondary = (176, 186, 204)
    elixir_bg = (176, 48, 232)

    img = Image.new("RGBA", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    font_title = _load_font(28, bold=True)
    font_badge = _load_font(22, bold=True)
    font_card = _load_font(19, bold=True)
    font_tag = _load_font(17, bold=True)

    draw.rectangle((0, 0, width, 62), fill=(18, 22, 32))
    draw.line((0, 62, width, 62), fill=panel_border, width=2)

    name_clean = _truncate(_sanitize_for_pillow(prediction.player_name), 22)
    draw.text((22, 14), name_clean, font=font_title, fill=text_primary)

    if prediction.tower_troop:
        tower_short = _truncate(prediction.tower_troop.ru_name, 20)
        tb = draw.textbbox((0, 0), tower_short, font=font_card)
        draw.text(
            (width - 178 - (tb[2] - tb[0]) - 22, 19),
            tower_short,
            font=font_card,
            fill=text_secondary,
        )

    pill_w, pill_h = 148, 42
    px0, py0 = width - 20 - pill_w, 10
    draw.rounded_rectangle((px0, py0, px0 + pill_w, py0 + pill_h), radius=21, fill=elixir_bg)
    el_txt = f"{prediction.avg_elixir:.1f} эл."
    eb = draw.textbbox((0, 0), el_txt, font=font_badge)
    draw.text(
        (px0 + (pill_w - (eb[2] - eb[0])) // 2, py0 + (pill_h - (eb[3] - eb[1])) // 2 - 2),
        el_txt,
        font=font_badge,
        fill=(255, 255, 255),
    )

    margin_x = 18
    gap_x = 14
    gap_y = 14
    grid_y = 74
    slot_w = (width - 2 * margin_x - 3 * gap_x) // 4
    slot_h = (height - grid_y - 16 - gap_y) // 2

    for idx, card in enumerate(prediction.cards[:8]):
        row = idx // 4
        col = idx % 4
        x0 = margin_x + col * (slot_w + gap_x)
        y0 = grid_y + row * (slot_h + gap_y)
        x1 = x0 + slot_w
        y1 = y0 + slot_h

        if card.is_hero:
            border, border_w = hero_border, 5
        elif card.is_evo:
            border, border_w = evo_border, 5
        else:
            border, border_w = panel_border, 2

        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=16,
            fill=panel_color,
            outline=border,
            width=border_w,
        )

        icon_path = icons_map.get((card.id, card.icon_variant))
        if icon_path and icon_path.exists():
            try:
                with Image.open(icon_path) as raw_icon:
                    icon = raw_icon.convert("RGBA")
                    icon.thumbnail((slot_w - 22, slot_h - 48), Image.Resampling.LANCZOS)
                    ix = x0 + (slot_w - icon.width) // 2
                    iy = y0 + 8 + ((slot_h - 46) - icon.height) // 2
                    img.alpha_composite(icon, (ix, iy))
            except Exception:
                pass

        if card.is_hero:
            draw.rounded_rectangle((x0 + 10, y0 + 10, x0 + 80, y0 + 36), radius=9, fill=hero_border)
            draw.text((x0 + 18, y0 + 13), "HERO", font=font_tag, fill=(14, 14, 18))
        elif card.is_evo:
            draw.rounded_rectangle((x0 + 10, y0 + 10, x0 + 70, y0 + 36), radius=9, fill=evo_border)
            draw.text((x0 + 19, y0 + 13), "EVO", font=font_tag, fill=(255, 255, 255))

        if card.elixir is not None:
            ex0, ey0 = x1 - 42, y0 + 10
            draw.ellipse((ex0, ey0, ex0 + 32, ey0 + 32), fill=elixir_bg)
            cb = draw.textbbox((0, 0), str(card.elixir), font=font_tag)
            draw.text(
                (ex0 + (32 - (cb[2] - cb[0])) // 2, ey0 + (32 - (cb[3] - cb[1])) // 2 - 2),
                str(card.elixir),
                font=font_tag,
                fill=(255, 255, 255),
            )

        cname = _truncate(card.ru_name, 15)
        nb = draw.textbbox((0, 0), cname, font=font_card)
        draw.text(
            (x0 + (slot_w - (nb[2] - nb[0])) // 2, y1 - 34),
            cname,
            font=font_card,
            fill=text_primary,
        )

    return img.convert("RGB")


def render_overlay_status_image(
    title: str,
    subtitle: str,
    accent: tuple[int, int, int] = (245, 247, 250),
) -> Image.Image:
    """Render a crisp 16:9 (960x540) status card for native overlay windows."""
    width, height = 960, 540
    img = Image.new("RGB", (width, height), (10, 12, 18))
    draw = ImageDraw.Draw(img)

    font_brand = _load_font(22, bold=True)
    font_title = _load_font(40, bold=True)
    font_sub = _load_font(26, bold=False)

    draw.rounded_rectangle(
        (28, 28, width - 28, height - 28),
        radius=24,
        fill=(18, 22, 32),
        outline=(52, 64, 88),
        width=3,
    )

    brand = "CLASH ROYALE DECK OPEN"
    bb = draw.textbbox((0, 0), brand, font=font_brand)
    draw.text(
        ((width - (bb[2] - bb[0])) // 2, 114),
        brand,
        font=font_brand,
        fill=(140, 152, 174),
    )

    clean_title = _truncate(_sanitize_for_pillow(title), 36)
    tb = draw.textbbox((0, 0), clean_title, font=font_title)
    draw.text(
        ((width - (tb[2] - tb[0])) // 2, 212),
        clean_title,
        font=font_title,
        fill=accent,
    )

    clean_sub = _truncate(_sanitize_for_pillow(subtitle), 56)
    sb = draw.textbbox((0, 0), clean_sub, font=font_sub)
    draw.text(
        ((width - (sb[2] - sb[0])) // 2, 294),
        clean_sub,
        font=font_sub,
        fill=(180, 190, 210),
    )
    return img

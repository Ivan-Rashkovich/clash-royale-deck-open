"""Analyze Clash Royale battle logs to predict an opponent's current deck."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Concise Russian names for crisp iOS notifications & Telegram captions.
# Any newly released card not listed here automatically falls back to its official English name.
CARD_NAMES_RU: dict[str, str] = {
    "Knight": "Рыцарь",
    "Archers": "Лучницы",
    "Goblins": "Гоблины",
    "Giant": "Гигант",
    "P.E.K.K.A": "П.Е.К.К.А.",
    "Minions": "Миньоны",
    "Balloon": "Шар",
    "Witch": "Ведьма",
    "Barbarians": "Варвары",
    "Golem": "Голем",
    "Skeletons": "Скелеты",
    "Valkyrie": "Валькирия",
    "Skeleton Army": "Армия скелетов",
    "Bomber": "Подрывник",
    "Musketeer": "Мушкетёр",
    "Baby Dragon": "Дракончик",
    "Prince": "Принц",
    "Wizard": "Колдун",
    "Mini P.E.K.K.A": "Мини-П.Е.К.К.А.",
    "Spear Goblins": "Гоблины-копейщики",
    "Giant Skeleton": "Гигантский скелет",
    "Hog Rider": "Хог",
    "Minion Horde": "Орда миньонов",
    "Ice Wizard": "Ледяной колдун",
    "Royal Giant": "Королевский гигант",
    "Guards": "Стражи",
    "Princess": "Принцесса",
    "Dark Prince": "Тёмный принц",
    "Three Musketeers": "Три мушкетёра",
    "Lava Hound": "Адская гончая",
    "Ice Spirit": "Ледяной дух",
    "Fire Spirit": "Огненный дух",
    "Miner": "Шахтёр",
    "Sparky": "Спарки",
    "Bowler": "Вышибала",
    "Lumberjack": "Дровосек",
    "Battle Ram": "Боевой таран",
    "Inferno Dragon": "Пламенный дракон",
    "Ice Golem": "Ледяной голем",
    "Mega Minion": "Мегаминьон",
    "Dart Goblin": "Гоблин с дротиками",
    "Goblin Gang": "Банда гоблинов",
    "Electro Wizard": "Громовержец",
    "Elite Barbarians": "Элитные варвары",
    "Hunter": "Охотник",
    "Executioner": "Палач",
    "Bandit": "Бандитка",
    "Royal Recruits": "Королевские рекруты",
    "Night Witch": "Ночная ведьма",
    "Bats": "Летучие мыши",
    "Royal Ghost": "Королевский призрак",
    "Ram Rider": "Всадница на баране",
    "Zappies": "Мини-генераторы",
    "Rascals": "Разбойники",
    "Cannon Cart": "Повозка с пушкой",
    "Mega Knight": "Мегарыцарь",
    "Skeleton Barrel": "Бочка со скелетами",
    "Flying Machine": "Летучка",
    "Wall Breakers": "Стенобои",
    "Royal Hogs": "Королевские кабаны",
    "Goblin Giant": "Гоблин-гигант",
    "Fisherman": "Рыбак",
    "Magic Archer": "Магический лучник",
    "Electro Dragon": "Электродракон",
    "Firecracker": "Огненная лучница",
    "Mighty Miner": "Шустрый шахтёр",
    "Elixir Golem": "Эликсирный голем",
    "Battle Healer": "Целительница-воин",
    "Skeleton King": "Король скелетов",
    "Archer Queen": "Королева лучниц",
    "Golden Knight": "Золотой рыцарь",
    "Monk": "Монах",
    "Skeleton Dragons": "Драконы-скелеты",
    "Mother Witch": "Ведьмина бабушка",
    "Electro Spirit": "Электродух",
    "Electro Giant": "Электрогигант",
    "Phoenix": "Феникс",
    "Little Prince": "Маленький принц",
    "Goblin Demolisher": "Гоблин-подрывник",
    "Goblin Machine": "Гоблинская машина",
    "Suspicious Bush": "Подозрительный куст",
    "Goblinstein": "Гоблинштейн",
    "Rune Giant": "Рунный гигант",
    "Berserker": "Берсерк",
    "Boss Bandit": "Босс-бандитка",
    # Buildings
    "Cannon": "Пушка",
    "Goblin Hut": "Хижина гоблинов",
    "Mortar": "Мортира",
    "Inferno Tower": "Адская башня",
    "Bomb Tower": "Башня-бомбёжка",
    "Barbarian Hut": "Хижина варваров",
    "Tesla": "Тесла",
    "Elixir Collector": "Сборщик эликсира",
    "X-Bow": "Арбалет",
    "Tombstone": "Надгробие",
    "Furnace": "Печь",
    "Goblin Cage": "Клетка с гоблином",
    "Goblin Drill": "Гоблинский бур",
    # Spells
    "Fireball": "Фаербол",
    "Arrows": "Стрелы",
    "Rage": "Ярость",
    "Rocket": "Ракета",
    "Goblin Barrel": "Гоблинская бочка",
    "Freeze": "Заморозка",
    "Mirror": "Зеркало",
    "Lightning": "Молния",
    "Zap": "Разряд",
    "Poison": "Яд",
    "Graveyard": "Кладбище",
    "The Log": "Бревно",
    "Tornado": "Торнадо",
    "Clone": "Клон",
    "Earthquake": "Землетрясение",
    "Barbarian Barrel": "Бочка с варваром",
    "Heal Spirit": "Дух исцеления",
    "Giant Snowball": "Снежок",
    "Royal Delivery": "Королевская почта",
    "Void": "Пустота",
    "Goblin Curse": "Проклятие гоблинов",
    # Tower troops
    "Tower Princess": "Принцесса башни",
    "Cannoneer": "Канонир",
    "Dagger Duchess": "Герцогиня с кинжалами",
    "Royal Chef": "Королевский повар",
}

EXCLUDED_MODE_KEYWORDS = (
    "draft",
    "2v2",
    "touchdown",
    "mirror",
    "heist",
    "ramp",
    "sudden",
    "triple",
    "capture",
    "boatbattle",
)

RANKED_BATTLE_TYPES = {"pathOfLegend", "PvP", "ranked"}


def card_display_name(english_name: str) -> str:
    return CARD_NAMES_RU.get(english_name, english_name)


@dataclass
class CardInfo:
    id: int
    name: str
    ru_name: str
    elixir: int | None
    level: int | None
    evolution_level: int = 0
    icon_url: str | None = None
    evo_icon_url: str | None = None
    hero_icon_url: str | None = None

    @property
    def is_evo(self) -> bool:
        return self.evolution_level == 1

    @property
    def is_hero(self) -> bool:
        return self.evolution_level >= 2

    @property
    def icon_variant(self) -> str:
        if self.is_hero and self.hero_icon_url:
            return "hero"
        if self.is_evo and self.evo_icon_url:
            return "evo"
        return "base"

    @property
    def active_icon_url(self) -> str | None:
        if self.is_hero and self.hero_icon_url:
            return self.hero_icon_url
        if self.is_evo and self.evo_icon_url:
            return self.evo_icon_url
        return self.icon_url


@dataclass
class DeckPrediction:
    player_tag: str
    player_name: str
    clan_name: str | None
    trophies: int
    cards: list[CardInfo]
    tower_troop: CardInfo | None
    avg_elixir: float
    games_with_deck: int
    wins: int
    losses: int
    mode_label: str
    last_played_ago: str
    source: str  # "battlelog" | "profile"
    alt_deck_summary: str | None = None
    match_confidence: float = 1.0
    extra_candidates: list[str] = field(default_factory=list)

    @property
    def evolutions(self) -> list[CardInfo]:
        return [c for c in self.cards if c.is_evo]

    @property
    def heroes(self) -> list[CardInfo]:
        return [c for c in self.cards if c.is_hero]

    def format_notification_text(self) -> str:
        """Compact 2-3 line summary built specifically for iOS / Android push banners."""
        badges = []
        if self.evolutions:
            badges.append("⚡" + ", ".join(c.ru_name for c in self.evolutions))
        if self.heroes:
            badges.append("👑" + ", ".join(c.ru_name for c in self.heroes))
        badge_part = (" " + " ".join(badges)) if badges else ""
        tower_part = ""
        if self.tower_troop and self.tower_troop.name != "Tower Princess":
            tower_part = f" | 🏰{self.tower_troop.ru_name}"

        header = f"{self.player_name} ({self.avg_elixir:.1f} эл.){badge_part}{tower_part}"
        cards_line = " • ".join(
            f"👑{c.ru_name}" if c.is_hero else (f"⚡{c.ru_name}" if c.is_evo else c.ru_name)
            for c in self.cards
        )
        return f"{header}\n{cards_line}"

    def format_telegram_caption(self) -> str:
        """Rich HTML caption optimized so even a collapsed 2-line iOS Telegram push shows the full deck."""
        badges = []
        if self.evolutions:
            badges.append("⚡" + ", ".join(c.ru_name for c in self.evolutions))
        if self.heroes:
            badges.append("👑" + ", ".join(c.ru_name for c in self.heroes))
        badge_str = f" | {' '.join(badges)}" if badges else ""

        cards_str = " • ".join(
            f"<b>👑{c.ru_name}</b>" if c.is_hero else (f"<b>⚡{c.ru_name}</b>" if c.is_evo else c.ru_name)
            for c in self.cards
        )
        clan_str = f" • 🛡 {_escape_html(self.clan_name)}" if self.clan_name else ""

        lines = [
            f"<b>⚔️ {_escape_html(self.player_name)}</b> ({self.avg_elixir:.1f} эл.){_escape_html(badge_str)}",
            f"🃏 {cards_str}",
            "",
            f"🏷 <code>{self.player_tag}</code>{clan_str} | 🏆 {self.trophies}",
            f"🎮 {self.mode_label}",
        ]
        if self.tower_troop:
            lines.append(f"🏰 <b>Башня:</b> {_escape_html(self.tower_troop.ru_name)}")

        if self.source == "battlelog":
            record = f"{self.wins}W-{self.losses}L"
            lines.append(
                f"📊 Последний бой: {self.last_played_ago} "
                f"({self.games_with_deck} игр с этой колодой, {record})"
            )
        else:
            lines.append("📊 Взято из активной колоды профиля (свежих 1v1 боёв нет)")

        if self.alt_deck_summary:
            lines.append(f"🔄 <i>Также недавно играл: {_escape_html(self.alt_deck_summary)}</i>")

        if self.extra_candidates:
            alts = ", ".join(self.extra_candidates[:2])
            lines.append(f"⚠️ <i>Похожие игроки: {_escape_html(alts)}</i>")

        return "\n".join(lines)


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _parse_battle_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        # Format: 20261207T201530.000Z
        return datetime.strptime(raw[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _human_time_ago(dt: datetime | None) -> str:
    if dt is None:
        return "недавно"
    delta = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    if delta < 90:
        return "только что"
    if delta < 3600:
        return f"{delta // 60} мин назад"
    if delta < 86400:
        return f"{delta // 3600} ч назад"
    return f"{delta // 86400} дн назад"


def _build_card_info(
    raw_card: dict[str, Any],
    catalog: dict[int, dict[str, Any]],
) -> CardInfo:
    cid = int(raw_card.get("id", 0))
    cat = catalog.get(cid, {})
    name = raw_card.get("name") or cat.get("name") or f"Card #{cid}"
    elixir = raw_card.get("elixirCost")
    if elixir is None:
        elixir = cat.get("elixirCost")
    icons = raw_card.get("iconUrls") or cat.get("iconUrls") or {}
    return CardInfo(
        id=cid,
        name=name,
        ru_name=card_display_name(name),
        elixir=int(elixir) if elixir is not None else None,
        level=raw_card.get("level"),
        evolution_level=int(raw_card.get("evolutionLevel") or 0),
        icon_url=icons.get("medium"),
        evo_icon_url=icons.get("evolutionMedium"),
        hero_icon_url=icons.get("heroMedium"),
    )


def _calc_avg_elixir(cards: list[CardInfo]) -> float:
    costs = [c.elixir for c in cards if c.elixir is not None and c.elixir > 0]
    if not costs:
        return 0.0
    return round(sum(costs) / len(costs), 1)


def _is_constructed_1v1(battle: dict[str, Any]) -> bool:
    team = battle.get("team") or []
    opponent = battle.get("opponent") or []
    if len(team) != 1 or len(opponent) != 1:
        return False
    cards = team[0].get("cards") or []
    if len(cards) != 8:
        return False
    mode_name = ((battle.get("gameMode") or {}).get("name") or "").lower()
    battle_type = (battle.get("type") or "").lower()
    for kw in EXCLUDED_MODE_KEYWORDS:
        if kw in mode_name or kw in battle_type:
            return False
    return True


def _mode_russian_label(battle: dict[str, Any]) -> str:
    btype = battle.get("type") or ""
    gmode = (battle.get("gameMode") or {}).get("name") or ""
    if btype == "pathOfLegend" or "ranked" in gmode.lower():
        return "🏆 Рейтинг (Path of Legends)"
    if btype == "PvP" or "ladder" in gmode.lower():
        return "⚔️ Кубки (Trophy Road)"
    if "challenge" in btype.lower() or "challenge" in gmode.lower():
        return "🎯 Испытание"
    if "river" in btype.lower():
        return "🚢 Клановые войны"
    return f"🎮 {gmode or btype or '1v1'}"


def analyze_player_deck(
    player: dict[str, Any],
    battlelog: list[dict[str, Any]],
    cards_catalog: dict[int, dict[str, Any]],
    match_confidence: float = 1.0,
    extra_candidates: list[str] | None = None,
) -> DeckPrediction:
    """Pick the opponent's most likely current deck from recent ranked/1v1 battles."""
    player_tag = player.get("tag", "#UNKNOWN")
    player_name = player.get("name", "Unknown")
    clan_name = (player.get("clan") or {}).get("name")
    trophies = int(player.get("trophies") or 0)

    valid_battles = [b for b in battlelog if _is_constructed_1v1(b)]

    # If the player played a constructed 1v1 match within the last 45 minutes,
    # prioritize THAT active mode (Classic 1v1 / Challenge / Ranked / Trophy Road)
    # instead of overriding it with an older ladder match from hours ago.
    pool = valid_battles
    if valid_battles:
        latest_dt = _parse_battle_time(valid_battles[0].get("battleTime"))
        latest_type = valid_battles[0].get("type") or ""
        is_active_session = (
            latest_dt is not None
            and (datetime.now(timezone.utc) - latest_dt).total_seconds() <= 45 * 60
        )
        if is_active_session and latest_type:
            same_mode = [b for b in valid_battles if (b.get("type") or "") == latest_type]
            if same_mode:
                pool = same_mode
        else:
            ranked_battles = [
                b for b in valid_battles if (b.get("type") or "") in RANKED_BATTLE_TYPES
            ]
            if ranked_battles:
                pool = ranked_battles

    if pool:
        # Group by deck fingerprint, strongly favoring the most recent 1-4 battles
        groups: dict[tuple[tuple[int, int], ...], dict[str, Any]] = {}
        for idx, battle in enumerate(pool[:12]):
            me = battle["team"][0]
            opp = battle["opponent"][0]
            cards = [_build_card_info(c, cards_catalog) for c in me["cards"]]
            fp = tuple(sorted((c.id, c.evolution_level) for c in cards))

            # Strong recency decay so a fresh deck switch wins over an older deck
            recency_weight = 1.0 / (1.0 + idx * 0.85)
            if idx == 0:
                recency_weight *= 1.6

            my_crowns = int(me.get("crowns") or 0)
            opp_crowns = int(opp.get("crowns") or 0)
            won = my_crowns > opp_crowns
            lost = my_crowns < opp_crowns

            if fp not in groups:
                support_raw = (me.get("supportCards") or [None])[0]
                tower = (
                    _build_card_info(support_raw, cards_catalog)
                    if support_raw
                    else None
                )
                groups[fp] = {
                    "cards": cards,
                    "tower": tower,
                    "score": 0.0,
                    "count": 0,
                    "wins": 0,
                    "losses": 0,
                    "latest_battle": battle,
                    "latest_time": _parse_battle_time(battle.get("battleTime")),
                }

            g = groups[fp]
            g["score"] += recency_weight
            g["count"] += 1
            if won:
                g["wins"] += 1
            elif lost:
                g["losses"] += 1

        ranked_groups = sorted(groups.values(), key=lambda x: x["score"], reverse=True)
        best = ranked_groups[0]

        alt_summary: str | None = None
        if len(ranked_groups) > 1 and ranked_groups[1]["count"] >= 2:
            alt_cards = ranked_groups[1]["cards"]
            alt_summary = ", ".join(c.ru_name for c in alt_cards[:4]) + "…"

        return DeckPrediction(
            player_tag=player_tag,
            player_name=player_name,
            clan_name=clan_name,
            trophies=trophies,
            cards=best["cards"],
            tower_troop=best["tower"],
            avg_elixir=_calc_avg_elixir(best["cards"]),
            games_with_deck=best["count"],
            wins=best["wins"],
            losses=best["losses"],
            mode_label=_mode_russian_label(best["latest_battle"]),
            last_played_ago=_human_time_ago(best["latest_time"]),
            source="battlelog",
            alt_deck_summary=alt_summary,
            match_confidence=match_confidence,
            extra_candidates=extra_candidates or [],
        )

    # Fallback: current deck from player profile
    raw_cards = player.get("currentDeck") or []
    cards = [_build_card_info(c, cards_catalog) for c in raw_cards[:8]]
    support_raw = (player.get("currentDeckSupportCards") or [None])[0]
    tower = _build_card_info(support_raw, cards_catalog) if support_raw else None

    return DeckPrediction(
        player_tag=player_tag,
        player_name=player_name,
        clan_name=clan_name,
        trophies=trophies,
        cards=cards,
        tower_troop=tower,
        avg_elixir=_calc_avg_elixir(cards),
        games_with_deck=0,
        wins=0,
        losses=0,
        mode_label="📋 Профиль игрока",
        last_played_ago="нет свежих боёв",
        source="profile",
        match_confidence=match_confidence,
        extra_candidates=extra_candidates or [],
    )

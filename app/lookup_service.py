"""Resilient opponent lookup service supporting #TAG, CJK/Unicode names, clans, and trophies."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

from app.cr_api import ClashRoyaleAPIError, ClashRoyaleClient, normalize_tag
from app.db import Database, normalize_name
from app.deck_analyzer import DeckPrediction, analyze_player_deck

logger = logging.getLogger(__name__)

TAG_REGEX = re.compile(r"^#?[0289PYLQGRJCUV]{3,12}$", re.IGNORECASE)


@dataclass
class LookupQuery:
    player_tag: str | None = None
    player_name: str | None = None
    clan_name: str | None = None
    trophies: int | None = None
    is_clanless: bool = False


@dataclass
class _Candidate:
    tag: str
    name: str
    clan_name: str | None
    trophies: int
    score: float


def is_player_tag(text: str) -> bool:
    return bool(TAG_REGEX.match(text.strip()))


def parse_manual_query(raw: str) -> LookupQuery:
    """Parse manual input like '#2PP', 'Nikita / ClanName', or 'PlayerName'."""
    text = raw.strip()
    if is_player_tag(text):
        return LookupQuery(player_tag=normalize_tag(text))

    for sep in ("/", "|", "\n"):
        if sep in text:
            parts = [p.strip() for p in text.split(sep, 1)]
            return LookupQuery(
                player_name=parts[0] or None,
                clan_name=parts[1] or None,
            )

    return LookupQuery(player_name=text)


def _name_similarity(query_raw: str, target_raw: str) -> float:
    """Compare both raw and NFKC-normalized names so stylized Unicode & CJK match well."""
    q_norm = normalize_name(query_raw)
    t_norm = normalize_name(target_raw)
    if not q_norm or not t_norm:
        return 0.0
    if q_norm == t_norm or query_raw.strip() == target_raw.strip():
        return 100.0

    # Combine WRatio and ratio; only use partial_ratio for longer strings (6+ chars) to avoid false matches
    s1 = fuzz.WRatio(q_norm, t_norm)
    s2 = fuzz.ratio(query_raw.strip(), target_raw.strip())
    if len(q_norm) >= 6:
        s3 = fuzz.partial_ratio(q_norm, t_norm) * 0.88
        return max(s1, s2, s3)
    return max(s1, s2)


def _clan_search_variants(clan_name: str) -> list[str]:
    """Generate clean search queries for CR API /clans?name=... (min 3 chars)."""
    variants: list[str] = []
    seen_lower: set[str] = set()

    def _add(val: str) -> None:
        v = " ".join(val.strip().split())
        if len(v) >= 3 and v.lower() not in seen_lower:
            seen_lower.add(v.lower())
            variants.append(v)

    cleaned = " ".join(clan_name.strip().split())
    _add(cleaned)
    _add(normalize_name(cleaned))

    # CamelCase split (e.g. ClashCanucks -> Clash Canucks)
    camel = re.sub(r"([a-z])([A-Z])", r"\1 \2", cleaned)
    _add(camel)

    # Longest alphanumeric/CJK token if OCR added noise around clan name
    tokens = re.findall(r"[\w\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]{3,}", cleaned)
    tokens.sort(key=len, reverse=True)
    for tok in tokens[:2]:
        _add(tok)

    return variants[:3]


def _space_split_candidates(clan_name: str) -> list[str]:
    """Generate candidate 2-word splits when OCR drops a space (e.g. ASSASSINSCREED -> ASSASSINS CREED)."""
    s = clan_name.strip()
    if " " in s or not (6 <= len(s) <= 22):
        return []
    return [f"{s[:i]} {s[i:]}" for i in range(3, len(s) - 2)]


def _extract_clan_tag_candidates(clan_name: str) -> list[str]:
    """Extract direct clan tags from Supercell-renamed clans like 'Clan #QJ9V90G8' (fixing OCR O -> Q/0)."""
    m = re.search(r"#([0-9A-Za-z]{4,12})", clan_name)
    if not m:
        return []
    raw = m.group(1).upper().replace("I", "L").replace("1", "L").replace("B", "8")
    candidates: list[str] = []

    def _add(t: str) -> None:
        tag = f"#{t}"
        if tag not in candidates:
            candidates.append(tag)

    if "O" in raw:
        # Supercell font renders 'Q' very similarly to 'O' (especially as the leading character)
        _add(raw.replace("O", "Q"))
        _add(raw.replace("O", "0"))
        if raw.startswith("O"):
            _add("Q" + raw[1:].replace("O", "0"))
    else:
        _add(raw)
    return candidates[:4]


class LookupService:
    def __init__(self, cr: ClashRoyaleClient, db: Database) -> None:
        self.cr = cr
        self.db = db

    async def lookup_by_tag(
        self,
        tag: str,
        match_confidence: float = 1.0,
        extra_candidates: list[str] | None = None,
    ) -> DeckPrediction:
        if not self.cr.cards_by_id:
            await self.cr.load_cards_catalog()

        player, battlelog = await asyncio.gather(
            self.cr.get_player(tag),
            self.cr.get_battlelog(tag),
        )
        # Passively harvest this player + all 25 recent opponents (including clanless players!)
        await self._harvest_battlelog_players(player, battlelog)

        return analyze_player_deck(
            player=player,
            battlelog=battlelog,
            cards_catalog=self.cr.cards_by_id,
            match_confidence=match_confidence,
            extra_candidates=extra_candidates,
        )

    async def _harvest_battlelog_players(
        self,
        player: dict[str, Any],
        battlelog: list[dict[str, Any]],
    ) -> None:
        """Passively index all players seen in a battlelog to improve future clanless lookups."""
        seen: dict[str, dict[str, Any]] = {}
        if player.get("tag") and player.get("name"):
            seen[player["tag"]] = {
                "tag": player["tag"],
                "name": player["name"],
                "clan": player.get("clan"),
                "trophies": player.get("trophies", 0),
            }
        for battle in battlelog:
            for side in ("team", "opponent"):
                for member in battle.get(side) or []:
                    mtag = member.get("tag")
                    mname = member.get("name")
                    if mtag and mname and mtag not in seen:
                        seen[mtag] = {
                            "tag": mtag,
                            "name": mname,
                            "clan": member.get("clan"),
                            "trophies": member.get("startingTrophies", 0),
                        }
        if seen:
            try:
                await self.db.upsert_leaderboard_players(list(seen.values()))
            except Exception as exc:
                logger.debug("Passive player harvest failed: %s", exc)

    async def lookup(self, query: LookupQuery) -> DeckPrediction | None:
        if query.player_tag:
            return await self.lookup_by_tag(query.player_tag)

        candidates: list[_Candidate] = []

        # 1. Primary path: search via Clan -> Clan Members (most reliable in official API)
        if query.clan_name:
            candidates.extend(await self._search_via_clan(query))

        # 2. Secondary path: search local cached global leaderboards (helps for clanless / top PoL players)
        if query.player_name and (not candidates or candidates[0].score < 85.0):
            lb_candidates = await self._search_via_leaderboard(query)
            candidates.extend(lb_candidates)

        if not candidates:
            return None

        # Deduplicate by player tag keeping highest score
        best_by_tag: dict[str, _Candidate] = {}
        for c in candidates:
            prev = best_by_tag.get(c.tag)
            if prev is None or c.score > prev.score:
                best_by_tag[c.tag] = c

        ranked = sorted(best_by_tag.values(), key=lambda x: x.score, reverse=True)

        # Try top candidates in order (safely skipping 404 deleted/stale tags)
        for idx, cand in enumerate(ranked[:4]):
            if cand.score < 58.0:
                break
            extras = [
                f"{c.name} ({c.tag})"
                for c in ranked[idx + 1 : idx + 3]
                if c.score >= cand.score - 12.0
            ]
            try:
                return await self.lookup_by_tag(
                    tag=cand.tag,
                    match_confidence=min(1.0, cand.score / 100.0),
                    extra_candidates=extras,
                )
            except ClashRoyaleAPIError as exc:
                if exc.status_code == 404:
                    logger.info("Skipping stale/404 candidate tag %s", cand.tag)
                    continue
                raise

        return None

    async def _search_via_clan(self, query: LookupQuery) -> list[_Candidate]:
        assert query.clan_name is not None

        # Fast path: Supercell-renamed clans literally contain their own tag (e.g. "Clan #QJ9V90G8")
        direct_tags = _extract_clan_tag_candidates(query.clan_name)
        if direct_tags:
            tag_members = await asyncio.gather(
                *(self._safe_get_members(t) for t in direct_tags),
                return_exceptions=False,
            )
            direct_results: list[_Candidate] = []
            q_norm = normalize_name(query.player_name or "")
            for ctag, members in zip(direct_tags, tag_members):
                if not members:
                    continue
                for m in members:
                    m_tag = m.get("tag")
                    m_name = m.get("name", "")
                    m_trophies = int(m.get("trophies") or 0)
                    if not m_tag:
                        continue
                    if query.player_name:
                        name_sim = _name_similarity(query.player_name, m_name)
                        if name_sim < 68.0:
                            m_tokens = re.findall(r"[a-z0-9]+", normalize_name(m_name))
                            if len(q_norm) >= 2 and q_norm in m_tokens:
                                name_sim = 76.0
                            else:
                                continue
                    else:
                        name_sim = 50.0
                    exact_bonus = 10.0 if (query.player_name and normalize_name(m_name) == q_norm) else 0.0
                    direct_results.append(
                        _Candidate(
                            tag=m_tag,
                            name=m_name,
                            clan_name=f"Clan {ctag}",
                            trophies=m_trophies,
                            score=name_sim * 0.78 + 22.0 + 6.0 + exact_bonus,
                        )
                    )
            if direct_results:
                direct_results.sort(key=lambda x: x.score, reverse=True)
                return direct_results

        variants = _clan_search_variants(query.clan_name)
        clans_by_tag: dict[str, dict[str, Any]] = {}

        for variant in variants:
            try:
                found = await self.cr.search_clans(variant, limit=200)
            except ClashRoyaleAPIError as exc:
                logger.warning("Clan search failed for '%s': %s", variant, exc)
                continue
            for clan in found:
                ctag = clan.get("tag")
                if ctag and ctag not in clans_by_tag:
                    clans_by_tag[ctag] = clan
            if len(clans_by_tag) >= 150:
                break

        # Fallback: if OCR merged a 2-word clan name without space (e.g. ASSASSINSCREED),
        # probe all plausible 2-word splits ONLY if we did NOT already find an exact clan match!
        q_clean_lower = (query.clan_name or "").strip().lower()
        has_exact_clan = any(
            (c.get("name") or "").strip().lower() == q_clean_lower
            for c in clans_by_tag.values()
        )
        if not has_exact_clan and len(clans_by_tag) < 5:
            splits = _space_split_candidates(query.clan_name)
            if splits:
                split_sem = asyncio.Semaphore(8)

                async def _search_split(sq: str) -> list[dict[str, Any]]:
                    async with split_sem:
                        try:
                            return await self.cr.search_clans(sq, limit=100)
                        except Exception:
                            return []

                split_results = await asyncio.gather(*(_search_split(sq) for sq in splits))
                for found in split_results:
                    for clan in found:
                        ctag = clan.get("tag")
                        if ctag and ctag not in clans_by_tag:
                            clans_by_tag[ctag] = clan

        if not clans_by_tag:
            return []

        def _clan_similarity(q_clan: str, c_name: str) -> float:
            s1 = _name_similarity(q_clan, c_name)
            # Also compare without spaces so "ASSASSINSCREED" == "ASSASSINS CREED" (100%)
            q_nosp = normalize_name(q_clan).replace(" ", "")
            c_nosp = normalize_name(c_name).replace(" ", "")
            s2 = fuzz.ratio(q_nosp, c_nosp) if (q_nosp and c_nosp) else 0.0
            return max(s1, s2)

        # Reject unrelated substring clans (e.g. "nda" returned by split "Amigosleye nda")
        filtered_clans = [
            c for c in clans_by_tag.values()
            if _clan_similarity(query.clan_name or "", c.get("name", "")) >= 68.0
        ]
        if not filtered_clans:
            return []

        def _clan_rank_key(clan: dict[str, Any]) -> tuple[int, float, int, int]:
            cname = clan.get("name", "")
            q = (query.clan_name or "").strip()
            exact_case = 2 if cname == q else (1 if cname.lower() == q.lower() else 0)
            sim = _clan_similarity(q, cname)
            clan_score = int(clan.get("clanScore") or 0)
            members_cnt = int(clan.get("members") or 0)
            return (exact_case, sim, clan_score, members_cnt)

        # Rank all returned clans (exact case + active clanScore first!)
        scored_clans = sorted(
            filtered_clans,
            key=_clan_rank_key,
            reverse=True,
        )

        sem = asyncio.Semaphore(16)

        async def _bounded_members(ctag: str) -> list[dict[str, Any]]:
            async with sem:
                return await self._safe_get_members(ctag)

        def _score_batch(
            clans_batch: list[dict[str, Any]],
            members_batch: list[list[dict[str, Any]]],
        ) -> list[_Candidate]:
            batch_results: list[_Candidate] = []
            for clan, members in zip(clans_batch, members_batch):
                cname = clan.get("name", "")
                clan_sim = _clan_similarity(query.clan_name or "", cname)
                exact_clan_bonus = 6.0 if cname == (query.clan_name or "").strip() else 0.0
                q_norm = normalize_name(query.player_name or "")
                allow_token_submatch = (
                    len(scored_clans) <= 3 and clan_sim >= 92.0 and len(q_norm) >= 2
                )

                for m in members:
                    m_tag = m.get("tag")
                    m_name = m.get("name", "")
                    m_trophies = int(m.get("trophies") or 0)
                    if not m_tag:
                        continue

                    if query.player_name:
                        name_sim = _name_similarity(query.player_name, m_name)
                        if name_sim < 72.0:
                            # Inside an exact unique clan, match stylized nicknames when OCR read a clean token (e.g. "tm" in "ραиυ∂10ѕ ™❤️")
                            m_tokens = re.findall(r"[a-z0-9]+", normalize_name(m_name))
                            if allow_token_submatch and q_norm in m_tokens:
                                name_sim = 76.0
                            else:
                                continue
                    else:
                        name_sim = 50.0

                    trophy_bonus = 0.0
                    if query.trophies and m_trophies:
                        diff = abs(query.trophies - m_trophies)
                        if diff <= 35:
                            trophy_bonus = 25.0
                        elif diff <= 120:
                            trophy_bonus = 12.0

                    exact_name_bonus = (
                        10.0
                        if query.player_name
                        and normalize_name(m_name) == normalize_name(query.player_name)
                        else 0.0
                    )
                    total_score = (
                        name_sim * 0.78
                        + clan_sim * 0.22
                        + exact_clan_bonus
                        + exact_name_bonus
                        + trophy_bonus
                    )
                    batch_results.append(
                        _Candidate(
                            tag=m_tag,
                            name=m_name,
                            clan_name=cname,
                            trophies=m_trophies,
                            score=total_score,
                        )
                    )
            return batch_results

        # Wave 1: scan top 30 clans (fast path: ~0.5s)
        wave1_clans = scored_clans[:30]
        wave1_members = await asyncio.gather(
            *(_bounded_members(c["tag"]) for c in wave1_clans),
            return_exceptions=False,
        )
        results = _score_batch(wave1_clans, wave1_members)

        # Wave 2: if no high-confidence match yet and there are more clans (common names like legenda/MEXICO),
        # scan next 50 clans in parallel!
        has_strong_match = any(r.score >= 95.0 for r in results)
        if not has_strong_match and len(scored_clans) > 30:
            wave2_clans = scored_clans[30:80]
            wave2_members = await asyncio.gather(
                *(_bounded_members(c["tag"]) for c in wave2_clans),
                return_exceptions=False,
            )
            results.extend(_score_batch(wave2_clans, wave2_members))

        return results

    async def _safe_get_members(self, clan_tag: str) -> list[dict[str, Any]]:
        try:
            return await self.cr.get_clan_members(clan_tag)
        except Exception as exc:
            logger.debug("Failed to load members for %s: %s", clan_tag, exc)
            return []

    async def _search_via_leaderboard(self, query: LookupQuery) -> list[_Candidate]:
        players = await self.db.get_all_leaderboard_players()
        if not players or not query.player_name:
            return []

        results: list[_Candidate] = []
        for p in players:
            name_sim = _name_similarity(query.player_name, p["name"])
            # Name-only lookup must be high-confidence so we never return an unrelated player
            min_threshold = 86.0 if query.is_clanless or not query.clan_name else 74.0
            if name_sim < min_threshold:
                continue

            clan_bonus = 0.0
            if query.is_clanless:
                if not p.get("clan_name"):
                    clan_bonus = 12.0
                else:
                    # Penalize players who are known to be in a clan when opponent is clanless
                    clan_bonus = -18.0
            elif query.clan_name and p.get("clan_name"):
                csim = _name_similarity(query.clan_name, p["clan_name"])
                if csim >= 75.0:
                    clan_bonus = 20.0
                elif csim < 40.0:
                    clan_bonus = -25.0

            trophy_bonus = 0.0
            if query.trophies and p.get("trophies"):
                diff = abs(query.trophies - int(p["trophies"]))
                if diff <= 60:
                    trophy_bonus = 20.0
                elif diff <= 200:
                    trophy_bonus = 10.0

            score = name_sim + clan_bonus + trophy_bonus
            if score < 72.0:
                continue

            results.append(
                _Candidate(
                    tag=p["tag"],
                    name=p["name"],
                    clan_name=p.get("clan_name"),
                    trophies=int(p.get("trophies") or 0),
                    score=score,
                )
            )

        results.sort(key=lambda x: x.score, reverse=True)
        return results[:5]

    async def sync_leaderboards(self) -> int:
        players = await self.cr.get_global_leaderboards(limit=1000)
        count = await self.db.upsert_leaderboard_players(players)
        logger.info("Synced %d global leaderboard players into SQLite", count)
        return count

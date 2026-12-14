"""Lightweight in-memory deck PNG + SSE push hub for native iOS, Android, and PC overlay clients.

Unlike browser HLS streaming, native clients render PNG frames directly into
AVSampleBufferDisplayLayer (iOS PiP) or Android/PC windows — zero server-side video encoding!
"""
from __future__ import annotations

import asyncio
import io
import time
from collections import deque
from dataclasses import dataclass, field

from PIL import Image

from app.deck_renderer import render_overlay_status_image

MAX_SUBSCRIBERS_PER_USER = 3


@dataclass
class _ClientState:
    png_bytes: bytes
    version: int = 0
    updated_at: float = field(default_factory=time.monotonic)
    subscribers: deque[asyncio.Queue[int]] = field(default_factory=deque)


class ClientDeckHub:
    def __init__(self) -> None:
        self._idle_png: bytes = _img_to_png_bytes(
            render_overlay_status_image(
                title="Окошко готово",
                subtitle="Заходи в Clash Royale — колода появится сама",
            )
        )
        self._states: dict[int, _ClientState] = {}

    def _get_or_create(self, telegram_id: int) -> _ClientState:
        st = self._states.get(telegram_id)
        if st is None:
            st = _ClientState(png_bytes=self._idle_png)
            self._states[telegram_id] = st
        return st

    def is_connected(self, telegram_id: int) -> bool:
        """True while the user has a native overlay app connected via SSE."""
        st = self._states.get(telegram_id)
        return bool(st and st.subscribers)

    def subscribe(self, telegram_id: int) -> asyncio.Queue[int]:
        st = self._get_or_create(telegram_id)
        while len(st.subscribers) >= MAX_SUBSCRIBERS_PER_USER:
            oldest = st.subscribers.popleft()
            try:
                oldest.put_nowait(-1)  # sentinel: displaced by newer connection
            except asyncio.QueueFull:
                pass
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=16)
        st.subscribers.append(q)
        return q

    def unsubscribe(self, telegram_id: int, q: asyncio.Queue[int]) -> None:
        st = self._states.get(telegram_id)
        if st is not None:
            try:
                st.subscribers.remove(q)
            except ValueError:
                pass

    def push_png(self, telegram_id: int, png_bytes: bytes) -> int:
        st = self._get_or_create(telegram_id)
        st.png_bytes = png_bytes
        st.version += 1
        st.updated_at = time.monotonic()
        for q in list(st.subscribers):
            try:
                q.put_nowait(st.version)
            except asyncio.QueueFull:
                pass
        return st.version

    def push_image(self, telegram_id: int, img: Image.Image) -> int:
        return self.push_png(telegram_id, _img_to_png_bytes(img))

    def push_status(
        self,
        telegram_id: int,
        title: str,
        subtitle: str,
        accent: tuple[int, int, int] = (255, 110, 110),
    ) -> int:
        img = render_overlay_status_image(title=title, subtitle=subtitle, accent=accent)
        return self.push_image(telegram_id, img)

    def get_latest_png(self, telegram_id: int) -> tuple[bytes, int]:
        st = self._get_or_create(telegram_id)
        return st.png_bytes, st.version


def _img_to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()

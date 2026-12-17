"""Drive a full fake phone call through `handle_conversation_socket` (roadmap phase 2).

The same driver code runs against scripted replies (offline, fast, deterministic) and against the
real Gemini API (live, `RUN_LIVE_PERSONA=1`). Only the chat factory differs.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable, Iterator
from unittest import mock

import app.main  # noqa: F401  (must load before app.son.stream to avoid a circular import)
from app.config import Settings
from app.contracts import DailyPulse, ParisEnvironment
from app.db import Database
from app.father import memory
from app.son import stream as stream_mod
from app.son.stream import handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step7 import _FakeWebSocket, _step7_settings, _ws_headers

DEFAULT_PHONE = "+2347067127487"


@contextlib.contextmanager
def fast_world() -> Iterator[None]:
    """Replace the network-backed Paris environment and daily pulse with fixed values."""

    async def _env(_now: Any = None) -> ParisEnvironment:
        return ParisEnvironment(
            paris_date=date(2026, 12, 10),
            weekday="Thursday",
            local_time="20:15",
            time_of_day="night",
            weather="clear sky",
            temperature=10.0,
        )

    async def _pulse(paris_date: date, _db: Any, _settings: Any = None) -> DailyPulse:
        return DailyPulse(
            paris_date=paris_date,
            micro_event="Benoît moved two gallery lights.",
            journal_post="Quiet evening near Père Lachaise.",
            book_progress="page 110 of La Vie devant soi",
            source="fallback",
        )

    with mock.patch.object(stream_mod, "get_paris_environment", _env), mock.patch.object(
        stream_mod, "get_or_create_daily_pulse", _pulse
    ):
        yield


@dataclass
class Exchange:
    caller: str | None  # None for Marie's opening
    marie: str  # everything Marie said in response, as sent to Twilio


@dataclass
class CallRecord:
    exchanges: list[Exchange] = field(default_factory=list)
    frames: list[dict[str, Any]] = field(default_factory=list)
    system_prompt: str = ""
    ended_by_marie: bool = False

    @property
    def opening(self) -> str:
        return self.exchanges[0].marie if self.exchanges else ""

    @property
    def marie_lines(self) -> list[str]:
        return [e.marie for e in self.exchanges]


class PersonaCall:
    """One fake call. Use as `async with PersonaCall(chat_factory) as call:`."""

    def __init__(
        self,
        chat_factory: Callable[[Settings, str], Any],
        *,
        settings: Settings | None = None,
        db: Database | None = None,
        phone: str = DEFAULT_PHONE,
        call_sid: str = "CA_PERSONA",
        time_scale: float = 1.0,
        reply_timeout: float = 20.0,
    ) -> None:
        self.settings = settings or _step7_settings()
        self.db = db if db is not None else Database(_FakeSupabaseClient())
        self.phone = phone
        self.call_sid = call_sid
        self.time_scale = time_scale
        self.reply_timeout = reply_timeout
        self.record = CallRecord()
        self.ws = _FakeWebSocket(
            [
                {
                    "type": "setup",
                    "callSid": call_sid,
                    "from": phone,
                    "to": phone,
                    "customParameters": {
                        "direction": "outbound",
                        "callToken": sign_call_token(call_sid, self.settings),
                    },
                }
            ],
            _ws_headers(self.settings),
        )
        self._chat_factory = chat_factory
        self._task: asyncio.Task[None] | None = None
        self._world = fast_world()

    # ---- lifecycle --------------------------------------------------------------------------

    async def __aenter__(self) -> "PersonaCall":
        self._world.__enter__()
        await memory.create_call_session(self.db, self.call_sid, self.phone, "outbound")

        def _factory(settings: Settings, prompt: str) -> Any:
            self.record.system_prompt = prompt
            return self._chat_factory(settings, prompt)

        self._task = asyncio.create_task(
            handle_conversation_socket(
                self.ws,  # type: ignore[arg-type]
                self.settings,
                self.db,
                chat_factory=_factory,
                rest_ender=lambda _s, _sid: None,
                reconnect_grace=0.05,
                time_scale=self.time_scale,
            )
        )
        opening = await self._next_reply(since=0)
        self.record.exchanges.append(Exchange(None, opening))
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        try:
            self.ws.disconnect()
            if self._task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._task, timeout=5.0)
            await asyncio.sleep(0.1)  # let the short reconnect grace finalize the call
        finally:
            self._world.__exit__(None, None, None)
            self.record.frames = list(self.ws.sent)
            self.record.ended_by_marie = any(f.get("type") == "end" for f in self.ws.sent)

    # ---- caller actions ---------------------------------------------------------------------

    async def say(self, text: str) -> str:
        """The caller speaks; returns what Marie says back."""
        since = len(self.ws.sent)
        self.ws.push({"type": "prompt", "voicePrompt": text, "last": True})
        reply = await self._next_reply(since=since)
        self.record.exchanges.append(Exchange(text, reply))
        return reply

    async def interrupt(self, heard: str) -> None:
        """The caller talks over Marie; `heard` is what Twilio says was played."""
        self.ws.push({"type": "interrupt", "utteranceUntilInterrupt": heard})
        await asyncio.sleep(0.05)

    async def wait_for_end(self, timeout: float = 8.0) -> bool:
        """Wait until Marie hangs up (an `end` frame is sent). Returns whether it happened."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if any(f.get("type") == "end" for f in self.ws.sent):
                return True
            await asyncio.sleep(0.02)
        return False

    async def stay_silent(self, until_end: bool = True, timeout: float = 5.0) -> list[str]:
        """Say nothing and collect Marie's nudges (needs a small `time_scale`)."""
        since = len(self.ws.sent)
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if until_end and any(f.get("type") == "end" for f in self.ws.sent[since:]):
                break
            await asyncio.sleep(0.02)
        return [f["token"] for f in self.ws.sent[since:] if f.get("type") == "text"]

    # ---- internals --------------------------------------------------------------------------

    async def _next_reply(self, *, since: int) -> str:
        """Wait for a text frame flagged `last` after `since`, then join the turn's tokens."""
        deadline = asyncio.get_running_loop().time() + self.reply_timeout
        while asyncio.get_running_loop().time() < deadline:
            frames = self.ws.sent[since:]
            if any(f.get("type") == "text" and f.get("last") for f in frames):
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("Marie did not finish speaking in time")
        await asyncio.sleep(0.03)  # let any trailing frames land
        return "".join(
            f["token"] for f in self.ws.sent[since:] if f.get("type") == "text"
        ).strip()


Driver = Callable[[PersonaCall], Awaitable[None]]

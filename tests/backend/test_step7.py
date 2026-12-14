"""Step 7 tests: Son ConversationRelay WebSocket loop, chunker, interrupts, tools, timers."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.contracts import DailyPulse, ParisEnvironment
from app.db import Database
from app.father import memory
from app.main import create_app
from app.son import stream as stream_mod
from app.son.lifecycle import clear_active_calls
from app.son.stream import SentenceChunker, get_active_sessions, handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient


def _step7_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "APP_ENV": "development",
        "APP_SECRET_KEY": "step7-secret",
        "PUBLIC_BASE_URL": "https://paris-world-voice.onrender.com",
        "TWILIO_ACCOUNT_SID": "AC123",
        "TWILIO_AUTH_TOKEN": "step7-twilio-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "GEMINI_API_KEY": "",
        "SKIP_TWILIO_SIGNATURE": False,
        "VOICE_MODE": "multi",
        "MAX_CONCURRENT_CALLS": 3,
        "MAX_CALL_DURATION_SECONDS": 900,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(autouse=True)
def _reset_stream_state(monkeypatch: pytest.MonkeyPatch) -> None:
    get_active_sessions().clear()
    clear_active_calls()

    async def _fast_env(_now: Any = None) -> ParisEnvironment:
        return ParisEnvironment(
            paris_date=date(2026, 12, 10),
            weekday="Thursday",
            local_time="20:15",
            time_of_day="night",
            weather="clear sky",
            temperature=10.0,
        )

    async def _fast_pulse(paris_date: date, _db: Any, _settings: Any = None) -> DailyPulse:
        return DailyPulse(
            paris_date=paris_date,
            micro_event="Benoît moved two gallery lights.",
            journal_post="Quiet evening near Père Lachaise.",
            book_progress="page 110 of La Vie devant soi",
            source="fallback",
        )

    monkeypatch.setattr(stream_mod, "get_paris_environment", _fast_env)
    monkeypatch.setattr(stream_mod, "get_or_create_daily_pulse", _fast_pulse)


async def _wait_until(predicate: Any, timeout: float = 1.5) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


def test_sentence_chunker_rules() -> None:
    c = SentenceChunker(max_chars=120)
    out = c.feed("Bonjour! Comment ")
    assert out == ["Bonjour! "]
    out2 = c.feed("ça va aujourd'hui?\nÇa va bien.")
    assert out2 == ["Comment ça va aujourd'hui?\n", "Ça va bien."]
    assert c.flush_remainder() == ""

    # Long text without punctuation breaks at <= 120 chars without splitting words
    c2 = SentenceChunker(max_chars=30)
    long_text = "Je vais marcher vers Bastille avec mon parapluie"
    chunks = c2.feed(long_text)
    assert len(chunks) >= 1
    assert len(chunks[0]) <= 31
    assert chunks[0].endswith(" ")
    rem = c2.flush_remainder()
    assert "".join(chunks) + rem == long_text


def test_ws_rejects_invalid_signature_with_1008() -> None:
    settings = _step7_settings()
    app = create_app(settings)
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/conversation"):
            pass
    assert exc_info.value.code == 1008


class _FakeWebSocket:
    def __init__(
        self,
        incoming: list[dict[str, Any]],
        headers: dict[str, str],
    ) -> None:
        self._incoming = asyncio.Queue()
        for item in incoming:
            self._incoming.put_nowait(json.dumps(item))
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.scope = {"query_string": b""}
        self.accepted = False
        self.closed_code: int | None = None
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code

    async def receive_text(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise WebSocketDisconnect(code=1000)
        return item

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def push(self, payload: dict[str, Any]) -> None:
        self._incoming.put_nowait(json.dumps(payload))

    def disconnect(self) -> None:
        self._incoming.put_nowait(None)


def _ws_headers(settings: Settings) -> dict[str, str]:
    sig = RequestValidator(settings.TWILIO_AUTH_TOKEN).compute_signature(
        "wss://paris-world-voice.onrender.com/ws/conversation", {}
    )
    return {"x-twilio-signature": sig}


@pytest.mark.asyncio
async def test_setup_prompts_interrupt_tool_and_end_call() -> None:
    settings = _step7_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    browser_sid = str(uuid4())
    call_sid = "CA_STREAM_1"
    await memory.create_call_session(
        db,
        call_sid,
        "+2348162388084",
        "outbound",
        browser_session_id=browser_sid,
        verified_for_session=True,
    )

    class _FakeChat:
        def __init__(self) -> None:
            self.calls = 0

        async def send_message_stream(self, message: Any):
            self.calls += 1
            if self.calls == 1:
                # Opening
                yield SimpleNamespace(text="Allô? Oui, bonsoir! ", function_calls=[])
                yield SimpleNamespace(text="Je suis Marie.", function_calls=[])
                return

            if isinstance(message, str) and "chaud" in message:
                # Tool call save_french_note + continuation
                fc = SimpleNamespace(
                    name="save_french_note",
                    args={
                        "mistake": "je suis chaud",
                        "correction": "j'ai chaud",
                        "explanation": "Use avoir chaud for heat.",
                    },
                    id="fc1",
                )
                yield SimpleNamespace(text="Haha, attends! ", function_calls=[fc])
                return

            if isinstance(message, list):
                # Continuation after tool response
                yield SimpleNamespace(text="En français, on dit j'ai chaud.", function_calls=[])
                return

            if isinstance(message, str) and "slow" in message:
                await asyncio.sleep(0.2)
                yield SimpleNamespace(text="Slow reply that should cancel.", function_calls=[])
                return

            if isinstance(message, str) and "interrupt" in message:
                await asyncio.sleep(0.2)
                yield SimpleNamespace(text="Long answer being interrupted.", function_calls=[])
                return

            if isinstance(message, str) and "bye" in message:
                fc_end = SimpleNamespace(
                    name="end_call",
                    args={"reason": "caller said goodbye"},
                    id="fc_end",
                )
                yield SimpleNamespace(text="Bonne soirée! ", function_calls=[fc_end])
                return

            yield SimpleNamespace(text="Fast reply!", function_calls=[])

    rest_ended: list[str] = []
    token = sign_call_token(call_sid, settings)
    ws = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid,
                "from": "+15551234567",
                "to": "+2348162388084",
                "direction": "outbound",
                "customParameters": {"direction": "outbound", "callToken": token},
            }
        ],
        _ws_headers(settings),
    )

    task = asyncio.create_task(
        handle_conversation_socket(
            ws,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _FakeChat(),
            rest_ender=lambda _s, sid: rest_ended.append(sid),
            time_scale=0.002,
        )
    )

    await _wait_until(lambda: any(m.get("type") == "text" and m.get("last") is True for m in ws.sent))
    # Setup produced opening tokens ending with last=True + call_started event
    text_msgs = [m for m in ws.sent if m["type"] == "text"]
    assert text_msgs[-1]["last"] is True
    assert "Marie" in "".join(m["token"] for m in text_msgs)
    assert any(ev["type"] == "call_started" for ev in fake_client.tables["browser_events"])

    # Partial prompt ignored
    before_count = len(ws.sent)
    ws.push({"type": "prompt", "voicePrompt": "partial", "last": False})
    await asyncio.sleep(0.03)
    assert len(ws.sent) == before_count

    # Second prompt cancels slow first prompt
    ws.push({"type": "prompt", "voicePrompt": "slow prompt", "last": True})
    await asyncio.sleep(0.01)
    ws.push({"type": "prompt", "voicePrompt": "quick", "last": True})
    await _wait_until(lambda: any("Fast reply!" in m.get("token", "") for m in ws.sent))

    # Tool call inserts french_note + browser_event
    ws.push({"type": "prompt", "voicePrompt": "je suis chaud", "last": True})
    await _wait_until(lambda: any("j'ai chaud" in m.get("token", "") for m in ws.sent))
    assert len(fake_client.tables["french_notes"]) == 1
    assert any(ev["type"] == "french_note" for ev in fake_client.tables["browser_events"])

    # Interrupt truncates history with [interrupted]
    ws.push({"type": "prompt", "voicePrompt": "interrupt me", "last": True})
    await asyncio.sleep(0.02)
    ws.push({"type": "interrupt", "utteranceUntilInterrupt": "Long answer"})
    await _wait_until(
        lambda: any("[interrupted]" in turn["text"] for turn in get_active_sessions()[call_sid].history)
    )

    # end_call sends goodbye then {"type": "end"} and REST backstop
    ws.push({"type": "prompt", "voicePrompt": "bye", "last": True})
    await _wait_until(lambda: any(m == {"type": "end"} for m in ws.sent) and rest_ended == [call_sid])

    ws.disconnect()
    await task


@pytest.mark.asyncio
async def test_gemini_failure_paths_and_silence_and_reconnect() -> None:
    settings = _step7_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)

    # 1. Slow Gemini triggers filler, then 3 consecutive errors trigger goodbye + end
    call_sid = "CA_FAIL_1"
    token = sign_call_token(call_sid, settings)

    class _FailingChat:
        def __init__(self) -> None:
            self.turn = 0

        async def send_message_stream(self, _message: Any):
            self.turn += 1
            if self.turn == 1:
                yield SimpleNamespace(text="Allô?", function_calls=[])
                return
            if self.turn == 2:
                await asyncio.sleep(0.04)
                raise RuntimeError("boom 1")
            raise RuntimeError("boom")

    ws_fail = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid,
                "from": "+2348011111111",
                "customParameters": {"direction": "inbound", "callToken": token},
            }
        ],
        _ws_headers(settings),
    )
    t_fail = asyncio.create_task(
        handle_conversation_socket(
            ws_fail,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _FailingChat(),
            rest_ender=lambda _s, _sid: None,
            filler_delay=1.0,
            turn_timeout=5.0,
            time_scale=0.01,
        )
    )
    await _wait_until(lambda: any("Allô?" in m.get("token", "") for m in ws_fail.sent))
    ws_fail.push({"type": "prompt", "voicePrompt": "one", "last": True})
    await _wait_until(lambda: any(stream_mod.FILLER_LINE in m.get("token", "") for m in ws_fail.sent))
    await _wait_until(lambda: len([m for m in ws_fail.sent if m.get("last") is True]) >= 2)
    ws_fail.push({"type": "prompt", "voicePrompt": "two", "last": True})
    await _wait_until(lambda: len([m for m in ws_fail.sent if m.get("last") is True]) >= 3)
    ws_fail.push({"type": "prompt", "voicePrompt": "three", "last": True})
    await _wait_until(
        lambda: any(stream_mod.CONSECUTIVE_FAILURE_GOODBYE in m.get("token", "") for m in ws_fail.sent)
        and any(m == {"type": "end"} for m in ws_fail.sent)
    )
    ws_fail.disconnect()
    await t_fail

    # 2. Silence timer nudges + goodbye and reconnect handling
    call_sid2 = "CA_SILENCE_1"
    token2 = sign_call_token(call_sid2, settings)

    class _QuietChat:
        async def send_message_stream(self, _message: Any):
            yield SimpleNamespace(text="Allô?", function_calls=[])

    ws_sil = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid2,
                "from": "+2348022222222",
                "customParameters": {"direction": "inbound", "callToken": token2},
            }
        ],
        _ws_headers(settings),
    )
    t_sil = asyncio.create_task(
        handle_conversation_socket(
            ws_sil,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _QuietChat(),
            rest_ender=lambda _s, _sid: None,
            time_scale=0.002,
        )
    )
    await _wait_until(
        lambda: any("still there" in m.get("token", "") for m in ws_sil.sent)
        and any("still hear me" in m.get("token", "") for m in ws_sil.sent)
        and any(m == {"type": "end"} for m in ws_sil.sent)
    )
    ws_sil.disconnect()
    await t_sil

    # 3. Reconnect restores active session within grace period
    call_sid3 = "CA_RECON_1"
    token3 = sign_call_token(call_sid3, settings)
    ws1 = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid3,
                "from": "+2348033333333",
                "customParameters": {"direction": "inbound", "callToken": token3},
            }
        ],
        _ws_headers(settings),
    )
    t1 = asyncio.create_task(
        handle_conversation_socket(
            ws1,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _QuietChat(),
            rest_ender=lambda _s, _sid: None,
            reconnect_grace=5.0,
            time_scale=0.05,
        )
    )
    await _wait_until(lambda: any("Allô?" in m.get("token", "") for m in ws1.sent))
    ws1.disconnect()
    await t1
    assert call_sid3 in get_active_sessions()

    ws2 = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid3,
                "connectionType": "reconnect",
                "from": "+2348033333333",
                "customParameters": {"direction": "inbound", "callToken": token3},
            }
        ],
        _ws_headers(settings),
    )
    t2 = asyncio.create_task(
        handle_conversation_socket(
            ws2,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _QuietChat(),
            rest_ender=lambda _s, _sid: None,
            reconnect_grace=0.5,
            time_scale=0.05,
        )
    )
    await _wait_until(lambda: any("line cut" in m.get("token", "") for m in ws2.sent))
    ws2.disconnect()
    await t2
    await _wait_until(lambda: call_sid3 not in get_active_sessions())


@pytest.mark.asyncio
async def test_awaits_coroutine_send_message_stream_like_google_genai() -> None:
    """Verify real google-genai AsyncChat coroutine-returning send_message_stream is awaited."""
    settings = _step7_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    call_sid = "CA_CORO_STREAM"

    class _CoroChat:
        async def send_message_stream(self, _message: Any):
            async def _gen():
                yield SimpleNamespace(text="Allô, c'est Marie! ", function_calls=[])
                yield SimpleNamespace(text="Ça va?", function_calls=[])

            return _gen()

    token = sign_call_token(call_sid, settings)
    ws = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid,
                "from": "+2347067127487",
                "customParameters": {"direction": "inbound", "callToken": token},
            }
        ],
        _ws_headers(settings),
    )
    t = asyncio.create_task(
        handle_conversation_socket(
            ws,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _CoroChat(),
            rest_ender=lambda _s, _sid: None,
            time_scale=0.01,
        )
    )
    await _wait_until(lambda: any("Ça va?" in m.get("token", "") for m in ws.sent))
    text_msgs = [m for m in ws.sent if m["type"] == "text"]
    assert text_msgs[-1]["last"] is True
    assert text_msgs[-1]["lang"] == "multi"
    assert "Allô, c'est Marie!" in "".join(m["token"] for m in text_msgs)
    ws.disconnect()
    await t


@pytest.mark.asyncio
async def test_end_call_finalizes_summary_without_self_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling end_call inside gen_task must persist call summary before closing."""
    settings = _step7_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    call_sid = "CA_SUMMARY_END"
    await memory.create_call_session(db, call_sid, "+2347067127487", "outbound")

    async def _fake_summary(*_args: Any, **_kwargs: Any) -> Any:
        return memory._CallSummarySchema(
            summary="Talked about weather in Nigeria and learned s'asseoir.",
            new_facts=["Job hunting in Nigeria"],
            french_level="beginner",
        )

    monkeypatch.setattr(memory, "_summarize_transcript_with_gemini", _fake_summary)

    class _EndChat:
        def __init__(self) -> None:
            self.n = 0

        async def send_message_stream(self, _msg: Any):
            self.n += 1

            async def _gen():
                if self.n == 1:
                    yield SimpleNamespace(text="Bonjour!", function_calls=[])
                elif self.n == 2:
                    yield SimpleNamespace(text="Cool!", function_calls=[])
                elif self.n == 3:
                    fc = SimpleNamespace(name="end_call", args={"reason": "bye"}, id="fc_end")
                    yield SimpleNamespace(text="Au revoir! ", function_calls=[fc])
                else:
                    yield SimpleNamespace(text="À bientôt!", function_calls=[])

            return _gen()

    token = sign_call_token(call_sid, settings)
    ws = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": call_sid,
                "from": "+14633301894",
                "to": "+2347067127487",
                "customParameters": {"direction": "outbound", "callToken": token},
            }
        ],
        _ws_headers(settings),
    )
    t = asyncio.create_task(
        handle_conversation_socket(
            ws,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _EndChat(),
            rest_ender=lambda _s, _sid: None,
            time_scale=0.002,
        )
    )
    await _wait_until(lambda: any("Bonjour!" in m.get("token", "") for m in ws.sent))
    ws.push({"type": "prompt", "voicePrompt": "Hello Marie", "last": True})
    await _wait_until(lambda: any("Cool!" in m.get("token", "") for m in ws.sent))
    ws.push({"type": "prompt", "voicePrompt": "Goodbye", "last": True})
    await _wait_until(lambda: call_sid not in get_active_sessions())
    ws.disconnect()
    await t

    row = fake_client.tables["call_sessions"][0]
    assert row["summary"] == "Talked about weather in Nigeria and learned s'asseoir."
    assert row["finalized_at"] is not None

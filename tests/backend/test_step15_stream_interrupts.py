"""stream.py tells the managed Gemini chat what the caller heard (roadmap steps 1.4 and 1.5)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

import app.main  # noqa: F401  (must load before app.son.stream to avoid a circular import)
from app.db import Database
from app.father import memory
from app.son import stream as stream_mod
from app.son.chat import INTERRUPTED_MARKER, ManagedGeminiChat
from app.son.stream import WRAP_UP_NOTE, get_active_sessions, handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step15_managed_chat import (
    ScriptedStream,
    function_response,  # noqa: F401
    has_function_call,
    has_function_response,
    roles,
    texts,
)
from tests.backend.test_step15_stream_cleanup import _setup_msg
from tests.backend.test_step7 import (  # noqa: F401  (_reset_stream_state is an autouse fixture)
    _FakeWebSocket,
    _reset_stream_state,
    _step7_settings,
    _wait_until,
    _ws_headers,
)

OPENING = "Allô, c'est Marie, comment tu vas aujourd'hui? "


def text_chunk(text: str) -> Any:
    return SimpleNamespace(text=text, function_calls=[])


def fc_chunk(name: str, args: dict[str, Any], call_id: str = "fc1") -> Any:
    return SimpleNamespace(text="", function_calls=[SimpleNamespace(name=name, args=args, id=call_id)])


class _Call:
    """One running fake call wired to a ManagedGeminiChat backed by a scripted Gemini."""

    def __init__(self, *replies: list[Any], settings: Any = None, **handler_kwargs: Any) -> None:
        self.settings = settings or _step7_settings()
        self.stream_fn = ScriptedStream(*replies)
        self.chats: list[ManagedGeminiChat] = []
        self.call_sid = "CA_INTERRUPT"
        self.db = Database(_FakeSupabaseClient())
        self.ws = _FakeWebSocket(
            [_setup_msg(self.call_sid, sign_call_token(self.call_sid, self.settings))],
            _ws_headers(self.settings),
        )
        self.handler_kwargs = handler_kwargs
        self.task: asyncio.Task[None] | None = None

    def _factory(self, _settings: Any, prompt: str) -> ManagedGeminiChat:
        chat = ManagedGeminiChat(self.stream_fn, prompt)
        self.chats.append(chat)
        return chat

    @property
    def chat(self) -> ManagedGeminiChat:
        return self.chats[0]

    async def start(self) -> None:
        await memory.create_call_session(self.db, self.call_sid, "+2347067127487", "outbound")
        self.task = asyncio.create_task(
            handle_conversation_socket(
                self.ws,  # type: ignore[arg-type]
                self.settings,
                self.db,
                chat_factory=self._factory,
                rest_ender=lambda _s, _sid: None,
                reconnect_grace=0.05,
                **self.handler_kwargs,
            )
        )
        await _wait_until(lambda: bool(self.chats))  # setup has built the chat

    async def stop(self) -> None:
        self.ws.disconnect()
        assert self.task is not None
        await asyncio.wait_for(self.task, timeout=3.0)
        await asyncio.sleep(0.1)  # let the short reconnect grace finalize the call


@pytest.mark.asyncio
async def test_interrupt_after_reply_finished_rewrites_gemini_history_to_what_was_heard() -> None:
    call = _Call([text_chunk(OPENING)])
    await call.start()
    await _wait_until(lambda: any("Marie" in m.get("token", "") for m in call.ws.sent))
    await _wait_until(lambda: len(call.chat.get_history()) == 2)

    call.ws.push({"type": "interrupt", "utteranceUntilInterrupt": "Allô, c'est Marie"})
    await _wait_until(lambda: INTERRUPTED_MARKER in texts(call.chat.get_history()[-1]))

    history = call.chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[1]) == f"Allô, c'est Marie {INTERRUPTED_MARKER}"
    await call.stop()


@pytest.mark.asyncio
async def test_interrupt_reporting_nothing_heard_is_not_replaced_by_what_was_sent() -> None:
    call = _Call([text_chunk(OPENING)])
    await call.start()
    await _wait_until(lambda: len(call.chat.get_history()) == 2)

    call.ws.push({"type": "interrupt", "utteranceUntilInterrupt": ""})
    await _wait_until(lambda: texts(call.chat.get_history()[-1]) == INTERRUPTED_MARKER)
    await call.stop()


@pytest.mark.asyncio
async def test_new_caller_prompt_during_generation_keeps_question_and_partial_reply() -> None:
    hold = asyncio.Event()
    call = _Call(
        [text_chunk("Bonjour! "), text_chunk("Comment ça va? "), hold],  # never finishes
        [text_chunk("Pardon, oui?")],
    )
    await call.start()
    await _wait_until(lambda: any("Bonjour" in m.get("token", "") for m in call.ws.sent))

    call.ws.push({"type": "prompt", "voicePrompt": "Attends, une question", "last": True})
    await _wait_until(lambda: len(call.stream_fn.requests) == 2)

    sent_contents, _ = call.stream_fn.requests[1]
    assert roles(sent_contents) == ["user", "model", "user"]
    assert texts(sent_contents[1]) == f"Bonjour! {INTERRUPTED_MARKER}"
    assert texts(sent_contents[2]) == "Attends, une question"
    await call.stop()


@pytest.mark.asyncio
async def test_interrupted_tool_turn_keeps_function_pair_and_heard_text() -> None:
    hold = asyncio.Event()
    note = {"mistake": "je suis chaud", "correction": "j'ai chaud", "explanation": "chaud means hot-tempered"}
    call = _Call(
        [text_chunk("Ah, on dit "), fc_chunk("save_french_note", note)],
        [text_chunk("j'ai chaud, voilà. "), text_chunk("C'est noté! "), hold],
    )
    await call.start()
    await _wait_until(lambda: len(call.stream_fn.requests) == 2)
    await _wait_until(lambda: any("voilà" in m.get("token", "") for m in call.ws.sent))

    call.ws.push({"type": "interrupt", "utteranceUntilInterrupt": "Ah, on dit j'ai chaud"})
    await _wait_until(lambda: INTERRUPTED_MARKER in texts(call.chat.get_history()[-1]))

    history = call.chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert has_function_call(history[1])
    assert has_function_response(history[2])
    assert texts(history[3]) == f"Ah, on dit j'ai chaud {INTERRUPTED_MARKER}"
    await call.stop()


@pytest.mark.asyncio
async def test_wrap_up_note_reaches_gemini_through_the_system_instruction() -> None:
    settings = _step7_settings(MAX_CALL_DURATION_SECONDS=100)
    call = _Call([text_chunk(OPENING)], [text_chunk("D'accord! ")], settings=settings, time_scale=0.02)
    await call.start()
    await _wait_until(lambda: len(call.stream_fn.requests) == 1)
    assert WRAP_UP_NOTE not in call.stream_fn.requests[0][1]

    await _wait_until(lambda: get_active_sessions()[call.call_sid].wrap_up_sent)
    call.ws.push({"type": "prompt", "voicePrompt": "Et alors?", "last": True})
    await _wait_until(lambda: len(call.stream_fn.requests) == 2)

    contents, instruction = call.stream_fn.requests[1]
    assert instruction.endswith(WRAP_UP_NOTE)
    assert "Internal note" not in "".join(texts(c) for c in contents)  # history stays clean
    await call.stop()


def test_plain_fake_chats_still_get_the_wrap_up_note_inline() -> None:
    session = stream_mod.CallSession(call_sid="CA_X", phone=None, direction="inbound")
    session.wrap_up_sent = True
    assert stream_mod._turn_notes(session) == WRAP_UP_NOTE
    assert session.notes_via_instruction is False  # inline fallback path stays active for fakes

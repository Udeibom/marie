"""ManagedGeminiChat: the application owns the Gemini history (roadmap phase 1).

The SDK chat object only records a turn after its stream is fully consumed, so an interrupted
turn vanished from Gemini's memory and Gemini never learned what the caller actually heard.
These tests pin the behaviour we want instead.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from app.son.chat import INTERRUPTED_MARKER, ManagedGeminiChat

# --------------------------------------------------------------------------- helpers


def text_chunk(text: str) -> Any:
    """A chunk shaped like the fakes used across the existing tests (no `candidates`)."""
    return SimpleNamespace(text=text, function_calls=[])


def fc_chunk(name: str, args: dict[str, Any], *, call_id: str = "fc1", signature: bytes | None = None) -> Any:
    """A chunk shaped like the real SDK response, carrying a function call and a thought signature."""
    part = types.Part(
        function_call=types.FunctionCall(name=name, args=args, id=call_id),
        thought_signature=signature,
    )
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))]
    )


class ScriptedStream:
    """Stands in for `client.aio.models.generate_content_stream`, one scripted reply per call."""

    def __init__(self, *replies: list[Any]) -> None:
        self.replies = list(replies)
        self.requests: list[tuple[list[types.Content], str]] = []

    async def __call__(self, contents: list[types.Content], instruction: str) -> Any:
        self.requests.append((list(contents), instruction))
        chunks = self.replies.pop(0)

        async def _gen():
            for chunk in chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                if isinstance(chunk, asyncio.Event):
                    await chunk.wait()  # hold the stream open until the task is cancelled
                    continue
                yield chunk

        return _gen()


async def drain(stream: Any) -> list[Any]:
    return [chunk async for chunk in stream]


def roles(contents: list[types.Content]) -> list[str]:
    return [c.role for c in contents]


def texts(content: types.Content) -> str:
    return "".join(p.text or "" for p in content.parts or [])


def has_function_call(content: types.Content) -> bool:
    return any(p.function_call for p in content.parts or [])


def has_function_response(content: types.Content) -> bool:
    return any(p.function_response for p in content.parts or [])


def make_chat(*replies: list[Any], **kwargs: Any) -> tuple[ManagedGeminiChat, ScriptedStream]:
    stream_fn = ScriptedStream(*replies)
    return ManagedGeminiChat(stream_fn, "SYSTEM PROMPT", **kwargs), stream_fn


def function_response(name: str = "save_french_note", call_id: str = "fc1") -> list[types.Part]:
    return [types.Part.from_function_response(name=name, response={"ok": True}, id=call_id)]


# --------------------------------------------------------------------------- normal turns


@pytest.mark.asyncio
async def test_completed_turn_is_recorded_and_sent_back_next_turn() -> None:
    chat, stream_fn = make_chat([text_chunk("Allô, "), text_chunk("c'est Marie!")], [text_chunk("Ça va?")])

    chunks = await drain(await chat.send_message_stream("Bonjour"))
    assert [c.text for c in chunks] == ["Allô, ", "c'est Marie!"]

    history = chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[1]) == "Allô, c'est Marie!"

    await drain(await chat.send_message_stream("Oui, et toi?"))
    sent_contents, instruction = stream_fn.requests[1]
    assert roles(sent_contents) == ["user", "model", "user"]
    assert texts(sent_contents[2]) == "Oui, et toi?"
    assert instruction == "SYSTEM PROMPT"


@pytest.mark.asyncio
async def test_turn_notes_are_appended_to_the_system_instruction_each_turn() -> None:
    chat, stream_fn = make_chat([text_chunk("One.")], [text_chunk("Two.")])
    notes = {"value": ""}
    chat.turn_notes_provider = lambda: notes["value"]

    await drain(await chat.send_message_stream("a"))
    notes["value"] = "Wrap up warmly."
    await drain(await chat.send_message_stream("b"))

    assert stream_fn.requests[0][1] == "SYSTEM PROMPT"
    assert stream_fn.requests[1][1] == "SYSTEM PROMPT\n\nWrap up warmly."


# --------------------------------------------------------------------------- interruptions


@pytest.mark.asyncio
async def test_interrupt_while_generating_keeps_the_caller_turn_and_only_what_was_heard() -> None:
    chat, stream_fn = make_chat([text_chunk("Bonjour, je suis "), text_chunk("très contente")], [text_chunk("Pardon!")])

    stream = await chat.send_message_stream("Salut Marie")
    first = await stream.__anext__()
    assert first.text == "Bonjour, je suis "
    await stream.aclose()  # the generation task is cancelled mid-reply

    chat.record_interruption("Bonjour, je")

    history = chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[0]) == "Salut Marie"
    assert texts(history[1]) == f"Bonjour, je {INTERRUPTED_MARKER}"

    await drain(await chat.send_message_stream("Désolé, continue"))
    sent_contents, _ = stream_fn.requests[1]
    assert roles(sent_contents) == ["user", "model", "user"]


@pytest.mark.asyncio
async def test_interrupt_before_anything_was_heard_records_a_bare_marker() -> None:
    chat, _ = make_chat([text_chunk("Je voulais dire")])
    stream = await chat.send_message_stream("Hey")
    await stream.__anext__()
    await stream.aclose()

    chat.record_interruption("")

    history = chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[1]) == INTERRUPTED_MARKER


@pytest.mark.asyncio
async def test_interrupt_after_generation_finished_rewrites_the_last_reply_to_what_was_heard() -> None:
    """Generation is fast, speech is slow: the caller usually interrupts a reply already stored in full."""
    full = "Alors, hier j'ai marché jusqu'à Bastille sous la pluie et j'ai adoré."
    chat, _ = make_chat([text_chunk(full)])
    await drain(await chat.send_message_stream("Raconte"))
    assert texts(chat.get_history()[1]) == full

    chat.record_interruption("Alors, hier j'ai marché")

    history = chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[1]) == f"Alors, hier j'ai marché {INTERRUPTED_MARKER}"

    chat.record_interruption("")  # a repeated interrupt event must not clobber the rewrite
    assert texts(chat.get_history()[1]) == f"Alors, hier j'ai marché {INTERRUPTED_MARKER}"


@pytest.mark.asyncio
async def test_a_new_turn_can_be_interrupted_after_an_earlier_interruption() -> None:
    chat, _ = make_chat([text_chunk("Première réponse.")], [text_chunk("Deuxième réponse longue.")])
    await drain(await chat.send_message_stream("un"))
    chat.record_interruption("Première")
    await drain(await chat.send_message_stream("deux"))
    chat.record_interruption("Deuxième")

    history = chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert texts(history[1]) == f"Première {INTERRUPTED_MARKER}"
    assert texts(history[3]) == f"Deuxième {INTERRUPTED_MARKER}"


@pytest.mark.asyncio
async def test_interrupt_with_nothing_to_rewrite_is_a_no_op() -> None:
    chat, _ = make_chat()
    chat.record_interruption("whatever")
    assert chat.get_history() == []


# --------------------------------------------------------------------------- function calling


@pytest.mark.asyncio
async def test_tool_turn_keeps_function_call_and_response_paired_with_thought_signature() -> None:
    chat, stream_fn = make_chat(
        [text_chunk("Ah, on dit "), fc_chunk("save_french_note", {"mistake": "a"}, signature=b"sig-1")],
        [text_chunk("j'ai chaud, voilà.")],
    )

    first = await drain(await chat.send_message_stream("Je suis chaud"))
    assert len(first) == 2

    # Mid-turn: the model's function call is held but not yet committed as a finished turn.
    mid = chat.get_history()
    assert roles(mid) == ["user", "model"]
    assert has_function_call(mid[1])

    await drain(await chat.send_message_stream(function_response()))

    sent_contents, _ = stream_fn.requests[1]
    assert roles(sent_contents) == ["user", "model", "user"]
    assert has_function_call(sent_contents[1])
    assert has_function_response(sent_contents[2])
    signed = [p for p in sent_contents[1].parts if p.function_call]
    assert signed[0].thought_signature == b"sig-1"  # Gemini needs this echoed back

    history = chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert texts(history[3]) == "j'ai chaud, voilà."


@pytest.mark.asyncio
async def test_interrupt_during_the_reply_after_a_tool_keeps_the_pair_and_rewrites_the_spoken_text() -> None:
    chat, _ = make_chat(
        [text_chunk("Ah, on dit "), fc_chunk("save_french_note", {"mistake": "a"})],
        [text_chunk("j'ai chaud, voilà, c'est noté."), text_chunk(" Autre chose?")],
    )
    await drain(await chat.send_message_stream("Je suis chaud"))
    stream = await chat.send_message_stream(function_response())
    await stream.__anext__()
    await stream.aclose()

    chat.record_interruption("Ah, on dit j'ai chaud")

    history = chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert has_function_call(history[1])
    assert texts(history[1]) == ""  # spoken words live in the final turn, not duplicated
    assert has_function_response(history[2])
    assert texts(history[3]) == f"Ah, on dit j'ai chaud {INTERRUPTED_MARKER}"


@pytest.mark.asyncio
async def test_interrupt_before_the_function_response_is_sent_drops_the_dangling_call() -> None:
    chat, _ = make_chat([text_chunk("Un instant "), fc_chunk("end_call", {"reason": "bye"})])
    await drain(await chat.send_message_stream("Au revoir"))
    assert has_function_call(chat.get_history()[1])

    chat.record_interruption("Un instant")

    history = chat.get_history()
    assert not any(has_function_call(c) for c in history), "a call without a response would be rejected by Gemini"
    assert roles(history) == ["user", "model"]
    assert texts(history[1]) == f"Un instant {INTERRUPTED_MARKER}"


@pytest.mark.asyncio
async def test_finished_tool_turn_interrupted_during_playback_is_rewritten_in_place() -> None:
    chat, _ = make_chat(
        [fc_chunk("update_caller_fact", {"city": "Lagos"})],
        [text_chunk("Lagos, génial! Il fait chaud là-bas, non?")],
    )
    await drain(await chat.send_message_stream("J'habite à Lagos"))
    await drain(await chat.send_message_stream(function_response("update_caller_fact")))

    chat.record_interruption("Lagos, génial!")

    history = chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert has_function_call(history[1]) and has_function_response(history[2])
    assert texts(history[3]) == f"Lagos, génial! {INTERRUPTED_MARKER}"


@pytest.mark.asyncio
async def test_function_response_without_a_pending_call_is_rejected() -> None:
    chat, _ = make_chat()
    with pytest.raises(RuntimeError):
        await chat.send_message_stream(function_response())


# --------------------------------------------------------------------------- failures and limits


@pytest.mark.asyncio
async def test_failed_generation_keeps_caller_words_and_merges_with_the_next_turn() -> None:
    chat, stream_fn = make_chat([RuntimeError("503 UNAVAILABLE")], [text_chunk("Me revoilà!")])

    with pytest.raises(RuntimeError):
        await drain(await chat.send_message_stream("Tu es là?"))

    await drain(await chat.send_message_stream("Allô?"))

    sent_contents, _ = stream_fn.requests[1]
    assert roles(sent_contents) == ["user"], "two caller messages in a row must reach Gemini as one turn"
    assert [p.text for p in sent_contents[0].parts] == ["Tu es là?", "Allô?"]


@pytest.mark.asyncio
async def test_history_is_trimmed_at_turn_boundaries_without_splitting_tool_pairs() -> None:
    replies: list[list[Any]] = []
    for _ in range(4):
        replies.append([fc_chunk("save_french_note", {"mistake": "x"})])
        replies.append([text_chunk("ok")])
    chat, _ = make_chat(*replies, max_contents=6)

    for i in range(4):
        await drain(await chat.send_message_stream(f"caller {i}"))
        await drain(await chat.send_message_stream(function_response()))

    history = chat.get_history()
    assert len(history) <= 6
    assert history[0].role == "user" and not has_function_response(history[0])
    # Every function call is directly followed by its response.
    for index, content in enumerate(history):
        if has_function_call(content):
            assert has_function_response(history[index + 1])
    assert texts(history[0]) == "caller 3" or texts(history[0]) == "caller 2"


@pytest.mark.asyncio
async def test_undo_pending_input_prevents_duplicate_user_text_on_retry() -> None:
    chat, stream_fn = make_chat([RuntimeError("503 UNAVAILABLE")], [text_chunk("Bonjour!")])

    with pytest.raises(RuntimeError):
        await drain(await chat.send_message_stream("Salut?"))

    chat.undo_pending_input()
    await drain(await chat.send_message_stream("Salut?"))

    sent_contents, _ = stream_fn.requests[1]
    assert roles(sent_contents) == ["user"]
    assert [p.text for p in sent_contents[0].parts] == ["Salut?"]
    history = chat.get_history()
    assert roles(history) == ["user", "model"]
    assert texts(history[0]) == "Salut?"
    assert texts(history[1]) == "Bonjour!"


@pytest.mark.asyncio
async def test_undo_pending_input_allows_tool_result_retry_without_runtime_error() -> None:
    chat, stream_fn = make_chat(
        [fc_chunk("save_french_note", {"mistake": "x"})],
        [RuntimeError("503 UNAVAILABLE")],
        [text_chunk("C'est noté.")],
    )
    await drain(await chat.send_message_stream("Comment on dit?"))

    with pytest.raises(RuntimeError):
        await drain(await chat.send_message_stream(function_response("save_french_note")))

    chat.undo_pending_input()
    await drain(await chat.send_message_stream(function_response("save_french_note")))

    sent_contents, _ = stream_fn.requests[2]
    assert roles(sent_contents) == ["user", "model", "user"]
    assert has_function_call(sent_contents[1])
    assert has_function_response(sent_contents[2])
    history = chat.get_history()
    assert roles(history) == ["user", "model", "user", "model"]
    assert texts(history[3]) == "C'est noté."

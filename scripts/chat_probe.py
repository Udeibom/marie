"""Live check of ManagedGeminiChat against the real Gemini API (roadmap step 1.7).

Not part of the test suite: it needs GEMINI_API_KEY and spends a few tokens.

    python scripts/chat_probe.py

What it proves, in order:
  1. Marie starts a long reply and the caller "interrupts" after a few words.
  2. We record only the words the caller heard.
  3. The caller asks "Wait, what were you saying?". Marie should refer only to the part that was
     heard, not to the rest of her generated answer.
  4. A function-calling turn (save_french_note) runs to completion and Gemini accepts the history
     (function call + response + thought signatures).
Read the printed output and judge it by eye.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from google.genai import types  # noqa: E402

import app.main  # noqa: E402,F401  (load before app.son.stream to avoid a circular import)
from app.config import get_settings  # noqa: E402
from app.father.tools import build_gemini_tools  # noqa: E402
from app.son.chat import ManagedGeminiChat, build_managed_chat  # noqa: E402

SYSTEM_PROMPT = (
    "You are Marie Moreau, a 28-year-old Parisian chatting on the phone. Speak in one to three short "
    "sentences, no markdown. If one of your earlier lines ends with [interrupted], the caller cut you "
    "off there and never heard the rest. Never say the bracketed word aloud. When the caller makes a "
    "real French mistake that changes the meaning, call save_french_note and keep talking."
)


async def say(chat: ManagedGeminiChat, message: str | list[types.Part]) -> tuple[str, list[types.FunctionCall]]:
    text, calls = "", []
    stream = await chat.send_message_stream(message)
    async for chunk in stream:
        for part in (chunk.candidates[0].content.parts if chunk.candidates and chunk.candidates[0].content else []) or []:
            if part.text:
                text += part.text
            if part.function_call:
                calls.append(part.function_call)
    return text, calls


async def main() -> int:
    settings = get_settings()
    if not settings.GEMINI_API_KEY.strip():
        print("GEMINI_API_KEY is not set; nothing to probe.")
        return 2

    chat = build_managed_chat(
        api_key=settings.GEMINI_API_KEY,
        model=settings.GEMINI_MODEL,
        system_prompt=SYSTEM_PROMPT,
        tools=build_gemini_tools(),
        max_output_tokens=220,
        temperature=0.85,
    )

    print("== 1. long reply, interrupted ==")
    reply, _ = await say(chat, "Tell me everything about your morning, in detail, step by step.")
    print("Marie generated:", reply)
    heard = " ".join(reply.split()[:6])
    print("Caller heard   :", heard)
    chat.record_interruption(heard)

    print("\n== 2. does she only know what was heard? ==")
    reply, _ = await say(chat, "Wait, sorry, what were you saying?")
    print("Marie:", reply)

    print("\n== 3. tool turn ==")
    reply, calls = await say(chat, "Hier je suis très chaud, il faisait trente degrés!")
    print("Marie (before tool):", reply, "| calls:", [c.name for c in calls])
    if calls:
        responses = [
            types.Part.from_function_response(name=c.name, response={"ok": True}, id=c.id) for c in calls
        ]
        reply, _ = await say(chat, responses)
        print("Marie (after tool):", reply)

    print("\n== history Gemini holds ==")
    for content in chat.get_history():
        kinds = [
            "text" if p.text else "call" if p.function_call else "response" if p.function_response else "?"
            for p in content.parts or []
        ]
        preview = "".join(p.text or "" for p in content.parts or [])[:70]
        print(f"{content.role:>5} {kinds} {preview!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

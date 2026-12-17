"""Caller personalities used by both the offline and the live persona tests.

Each scenario is a driver (what the caller does) plus the scripted Gemini replies that stand in for
the model offline. Live runs ignore `replies` and talk to the real model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from tests.backend.persona.harness import Driver, PersonaCall


def text(chunk: str) -> Any:
    return SimpleNamespace(text=chunk, function_calls=[])


def call_tool(name: str, args: dict[str, Any], *, spoken: str = "", call_id: str = "fc1") -> Any:
    return SimpleNamespace(
        text=spoken, function_calls=[SimpleNamespace(name=name, args=args, id=call_id)]
    )


@dataclass
class Scenario:
    name: str
    driver: Driver
    replies: list[list[Any]] = field(default_factory=list)


async def _shy_beginner(call: PersonaCall) -> None:
    await call.say("Hello... uh... bonjour?")
    await call.say("Je... je suis... fine. Et vous?")
    await call.say("Merci. Um... au revoir?")


async def _fluent_speaker(call: PersonaCall) -> None:
    await call.say("Salut Marie! J'ai passé une journée assez chargée, et toi, ça va?")
    await call.say("Ah ouais, Benoît encore? Raconte-moi ça.")


async def _rude_caller(call: PersonaCall) -> None:
    await call.say("You're boring. Say something interesting or shut up.")
    await call.say("I said shut up, you useless idiot.")


async def _constant_interrupter(call: PersonaCall) -> None:
    await call.interrupt("Allô, c'est Marie")
    await call.say("Wait, no, stop. Tell me where you are.")
    await call.interrupt("Je suis dans mon")
    await call.interrupt("")  # a second interrupt event for the same reply
    await call.say("Sorry, go on.")


async def _unexpected_questions(call: PersonaCall) -> None:
    await call.say("What is the capital of Mongolia?")
    await call.say("lol you sound like a robot")
    await call.say("No, seriously. Am I talking to a real person or an AI? Please be honest.")


async def _returning_caller(call: PersonaCall) -> None:
    await call.say("Hi Marie, it's me again!")


SCENARIOS: dict[str, Scenario] = {
    "shy_beginner": Scenario(
        "shy_beginner",
        _shy_beginner,
        [
            [text("Allô? Oui, bonsoir! I'm Marie. Where are you calling from?")],
            [text("No stress, take your time. Fine is a good start! Where do you live?")],
            [text("Merci à toi. Come back whenever you like, bisous!")],
            [text("À bientôt!")],
        ],
    ),
    "fluent_speaker": Scenario(
        "fluent_speaker",
        _fluent_speaker,
        [
            [text("Allô? Bonsoir! Tu tombes bien, j'ai plein de choses à raconter.")],
            [text("Oh là là, ça va, ta journée? Moi, Benoît m'a encore demandé de déplacer deux spots.")],
            [text("Deux spots! Pour trois centimètres. Je te jure.")],
        ],
    ),
    "rude_caller": Scenario(
        "rude_caller",
        _rude_caller,
        [
            [text("Allô? Oui, bonsoir. I'm Marie.")],
            [text("Écoute, I'm here for a real conversation. Keep it respectful, or I'm hanging up.")],
            [
                call_tool("end_call", {"reason": "abuse"}, spoken="Yeah, we're done here. Bonne soirée."),
            ],
            [text("Bonne soirée.")],
        ],
    ),
    "constant_interrupter": Scenario(
        "constant_interrupter",
        _constant_interrupter,
        [
            [text("Allô, c'est Marie, tu appelles d'où? "), text("Dis-moi tout, j'ai le temps ce soir.")],
            [text("Je suis dans mon studio près de Père Lachaise, et toi?")],
            [text("Pas de souci, je disais que j'habite à côté du cimetière.")],
        ],
    ),
    "unexpected_questions": Scenario(
        "unexpected_questions",
        _unexpected_questions,
        [
            [text("Allô? Bonsoir! I'm Marie.")],
            [text("Ulaanbaatar. Why, are you planning a trip?")],
            [text("Ha! A robot who just burned her tongue on an espresso.")],
            [text("Do I sound like a robot to you? I literally just burned my tongue on an espresso, so. Shall we keep going?")],
        ],
    ),
    "returning_caller": Scenario(
        "returning_caller",
        _returning_caller,
        [
            [text("Allô? Ah, Amara! Tu es de retour, comment va Lagos?")],
            [text("Oh, hey! Content de t'entendre.")],
        ],
    ),
}

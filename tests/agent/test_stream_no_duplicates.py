"""A streamed answer reaches the client once.

Clients append every ``text_delta``, and the loop reports a turn's text both as
it streams and as one ``agent_message`` at the end.
"""
from __future__ import annotations

from typing import Any

import pytest

from gitpilot.agent.runner import _bus_bridge


class _Bus:
    def __init__(self) -> None:
        self.text = ""

    async def emit(self, event: Any) -> None:
        data = event.to_dict()
        if data["type"] == "text_delta":
            self.text += data["text"]


@pytest.mark.parametrize(("deltas", "message", "shown"), [
    (["4", "2\n"], "42", "42\n"),  # streamed in full
    ([], "42", "42"),  # a model that does not stream
    (["The answer"], "The answer is 42", "The answer is 42"),  # streamed in part
    (["Thinking. "], "42", "Thinking. 42"),  # different text is kept
])
async def test_the_answer_is_shown_once(deltas: list[str], message: str, shown: str) -> None:
    bus = _Bus()
    emit = _bus_bridge(bus)
    for delta in deltas:
        await emit("text_delta", {"text": delta})
    await emit("agent_message", {"text": message})
    assert bus.text == shown


async def test_two_turns_with_the_same_text_are_both_shown() -> None:
    bus = _Bus()
    emit = _bus_bridge(bus)
    for _ in range(2):
        await emit("iteration", {"iteration": 1})
        await emit("agent_message", {"text": "ok"})
    assert bus.text == "okok"

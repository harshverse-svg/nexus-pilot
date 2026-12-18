"""UltronAgent — routes channel messages (Telegram) through the Ultron brain.

The brain adds Gmail (read + approval-gated send) and live data tools on top
of the OmniRoute cloud combo; see ``ultron.server.ultron_brain``.
"""

from __future__ import annotations

from typing import Any, Optional

from ultron.agents._stubs import AgentContext, AgentResult, BaseAgent
from ultron.core.registry import AgentRegistry


@AgentRegistry.register("ultron")
class UltronAgent(BaseAgent):
    agent_id = "ultron"

    def run(
        self, input: str, context: Optional[AgentContext] = None, **kwargs: Any
    ) -> AgentResult:
        from ultron.engine._openai_compat import messages_to_dicts
        from ultron.server.ultron_brain import reply

        self._emit_turn_start(input)
        messages = messages_to_dicts(self._build_messages(input, context))
        # ponytail: one draft slot for the channel; Telegram is locked to one chat.
        text, _ = reply("telegram", messages)
        from ultron.engine.openai_compat_engines import OmniRouteEngine

        text = OmniRouteEngine._persona(text)  # name swapped in by the channel
        self._emit_turn_end(content_length=len(text))
        return AgentResult(content=text, turns=1)


__all__ = ["UltronAgent"]

"""The run's messages, set by the agent loop before a tool is matched, so a tool can tell an address
the user or a record supplied from one the model made up."""

from contextvars import ContextVar

from .provider import LlmMessage

run_transcript: ContextVar[list[LlmMessage] | None] = ContextVar("run_transcript", default=None)

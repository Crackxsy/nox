"""Typed view of the ``ai`` section of config/defaults.yaml (router/providers).

The core config agent owns ``nox.core.config``; these models are the AI package's own contract for
the ``ai`` subtree so the router and providers can be constructed from a plain mapping.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from nox.ai.base import AiRole

#: The local model Nox asks Ollama for unless the user chose another. `config/defaults.yaml` and
#: `nox.core.config` repeat the name; a test holds the three to each other.
DEFAULT_OLLAMA_MODEL = "qwen3:4b-instruct"


class RouterConfig(BaseModel):
    """``ai.router``. Per-role chains default to the fallback chain; ``roles`` overrides them."""

    model_config = ConfigDict(extra="ignore")

    default_reasoner: str = "claude_code"
    #: Everyday turns: the local model first, Claude when it cannot answer. `default_reasoner`
    #: goes first for hard turns (`nox.ai.escalation`).
    fallback_chain: list[str] = Field(default_factory=lambda: ["ollama", "claude_code", "rules"])
    background_budget_share: float = Field(default=0.30, ge=0.0, le=1.0)
    reserve_for_stream: bool = True
    roles: dict[str, list[str]] = Field(default_factory=dict)
    health_ttl_s: float = Field(default=60.0, gt=0.0)
    #: How long a chat request waits for the first sign of an answer before the next model is
    #: asked; the whole request keeps its own, longer limit (`AiRequest.timeout_s`).
    first_chunk_timeout_s: float = Field(default=20.0, gt=0.0)
    budget_warmup_tokens: int = Field(default=2000, ge=0)

    def chain_for(self, role: AiRole) -> list[str]:
        """Provider ids to try, in order, for ``role``."""
        explicit = self.roles.get(role.value)
        if explicit:
            return list(explicit)
        if role is AiRole.CLASSIFY:
            return ["rules"]
        if role is AiRole.CODE:
            return ["claude_code"]
        if role is AiRole.REASON:
            rest = [p for p in self.fallback_chain if p != self.default_reasoner]
            return [self.default_reasoner, *rest]
        return list(self.fallback_chain)


class ClaudeCodeConfig(BaseModel):
    """``ai.providers.claude_code``. The CLI brings its own login; no secrets configured here."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    command: str = "claude"
    #: Use Claude although it costs money on top of the subscription: an API key, a Console or
    #: Bedrock/Vertex account, or extra usage after the plan limit.
    allow_paid_usage: bool = False
    timeout_s: float = Field(default=120.0, gt=0.0)
    model: str = ""  # empty = CLI default; alias (sonnet, haiku) or full id
    safe_mode: bool = True  # --safe-mode: no user hooks/plugins/MCP in Nox requests
    max_budget_usd: float = Field(default=0.0, ge=0.0)  # 0 = no per-request cap
    #: Health also sends a real 1-token request every time the router's health result expires.
    #: Costs quota and a process start each time, so it is off: health is then derived from the
    #: answers Nox actually gets plus local checks (`--version`, `auth status`) that call no model.
    health_roundtrip: bool = False
    #: Conversation turns go to one long-lived Claude Code process (`--input-format stream-json`)
    #: with Nox's tools over MCP; off = a fresh `claude -p` per turn, without tools.
    persistent: bool = True
    #: Start that session at boot, so the first turn does not wait for a cold start.
    prewarm: bool = True
    #: `--effort` for the conversation session. "low" answers in about a second on sonnet with
    #: no measurable loss on the answer-quality set; "" = the CLI's default.
    effort: str = "low"
    #: Model for turns routed to the reasoning chain ("denk nach", long ungrounded questions);
    #: switched inside the running session. "" = the same model as every other turn.
    reason_model: str = "opus"
    #: A session is replaced after this many turns, so its context and cost per turn stay bounded.
    session_turns: int = Field(default=40, ge=1)
    #: Claude Code's own agent turns per user turn; the real limit is Nox's `TurnBudget`.
    session_max_turns: int = Field(default=25, ge=1)
    #: Allow Anthropic's server-side web search in privacy mode full/balanced.
    web_search: bool = True


class OllamaConfig(BaseModel):
    """``ai.providers.ollama``."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    base_url: str = "http://127.0.0.1:11434"
    model: str = DEFAULT_OLLAMA_MODEL
    cpu_model: str = ""  # model when the GPU is not allowed; empty = same model
    embed_model: str = "nomic-embed-text"
    gpu_allowed_modes: list[str] = Field(
        default_factory=lambda: ["companion", "coding", "research", "work", "idle"]
    )
    timeout_s: float = Field(default=60.0, gt=0.0)
    #: How long the server keeps the model in memory after a request. Loading `llama3.2:3b` costs
    #: about 3.7 s of time-to-first-token, answering from a loaded one about 60 ms, so an assistant
    #: that is spoken to a few times an hour should not have to pay that load again each time.
    keep_alive: str = "30m"
    #: Load the chat model once, when the health probe first finds it, so the first thing the user
    #: says is answered by a warm model; later only real requests extend `keep_alive`. Never while
    #: a watched game runs. Turn it off to load on the first request only.
    preload: bool = True


class ProvidersConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    claude_code: ClaudeCodeConfig = Field(default_factory=ClaudeCodeConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)


class AiConfig(BaseModel):
    """The whole ``ai`` section."""

    model_config = ConfigDict(extra="ignore")

    router: RouterConfig = Field(default_factory=RouterConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> AiConfig:
        """Build from the ``ai`` subtree of a loaded config mapping."""
        return cls.model_validate(dict(data or {}))


def load_ai_config(path: Path) -> AiConfig:
    """Load the ``ai`` section from a YAML config file (defaults.yaml layout)."""
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    section = raw.get("ai", {}) if isinstance(raw, dict) else {}
    return AiConfig.from_mapping(section)

"""Pluggable model access. Everything AI-facing depends on these small protocols,
so the system runs offline (mocks / hash embeddings) and with OpenAI when a key is set."""
from __future__ import annotations

import hashlib
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

EMBED_DIM = 1536  # matches text-embedding-3-small and the DB column


class LLM(Protocol):
    name: str

    async def complete_json(self, system: str, user: str, schema: dict) -> dict: ...

    async def chat(self, messages: list[dict], tools: list[dict]) -> "ChatResult": ...

    # optional: models that can read page images implement this (checked with hasattr)
    # async def complete_json_images(self, system, user, images: list[bytes], schema) -> dict


class Embedder(Protocol):
    name: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class ToolCall:
    name: str
    arguments: dict
    id: str = ""


@dataclass
class ChatResult:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


# ---------------------------------------------------------------- offline implementations
_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class HashEmbedder:
    """Deterministic feature-hashing embedder (unigrams + bigrams, sublinear tf).
    Offline stand-in for a neural embedder: it captures lexical overlap, NOT semantics.
    Retrieval numbers produced with it must not be reported as dense-model results."""
    name = "hash-1536"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    @staticmethod
    def _one(text: str) -> list[float]:
        toks = tokenize(text)
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        vec = [0.0] * EMBED_DIM
        counts: dict[int, float] = {}
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            idx = h % EMBED_DIM
            sign = 1.0 if (h >> 63) & 1 else -1.0
            counts[idx] = counts.get(idx, 0.0) + sign
        for i, c in counts.items():
            if c == 0:
                continue
            vec[i] = math.copysign(1 + math.log(abs(c)), c)
        n = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / n for v in vec]


class MockLLM:
    """Scripted LLM for tests. `json_handler(system, user, schema)` and
    `chat_handler(messages, tools)` can be supplied; otherwise raises."""
    name = "mock"

    def __init__(self, json_handler=None, chat_handler=None):
        self.json_handler, self.chat_handler = json_handler, chat_handler
        self.calls: list[tuple[str, Any]] = []

    async def complete_json(self, system, user, schema):
        self.calls.append(("json", user))
        if not self.json_handler:
            raise RuntimeError("MockLLM has no json_handler")
        return self.json_handler(system, user, schema)

    async def complete_json_images(self, system, user, images, schema):
        self.calls.append(("vision", len(images)))
        if not self.json_handler:
            raise RuntimeError("MockLLM has no json_handler")
        return self.json_handler(system, user, schema)

    async def chat(self, messages, tools):
        self.calls.append(("chat", messages))
        if not self.chat_handler:
            raise RuntimeError("MockLLM has no chat_handler")
        return self.chat_handler(messages, tools)


# ---------------------------------------------------------------- OpenAI implementations
class OpenAILLM:
    def __init__(self, model: str | None = None):
        from openai import AsyncOpenAI  # lazy: optional dependency at runtime
        self.client = AsyncOpenAI()
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        self.name = f"openai:{self.model}"

    async def complete_json(self, system, user, schema):
        import json
        r = await self.client.chat.completions.create(
            model=self.model, temperature=0,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "result", "schema": schema, "strict": False}})
        return json.loads(r.choices[0].message.content)

    async def complete_json_images(self, system, user, images, schema):
        import base64
        import json
        content = [{"type": "text", "text": user}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
            for i in images]
        r = await self.client.chat.completions.create(
            model=self.model, temperature=0,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "result", "schema": schema, "strict": False}})
        return json.loads(r.choices[0].message.content)

    async def chat(self, messages, tools):
        import json
        r = await self.client.chat.completions.create(
            model=self.model, temperature=0, messages=messages,
            tools=[{"type": "function", "function": t} for t in tools] or None)
        m = r.choices[0].message
        calls = [ToolCall(c.function.name, json.loads(c.function.arguments or "{}"), c.id)
                 for c in (m.tool_calls or [])]
        return ChatResult(content=m.content, tool_calls=calls)


class OpenAIEmbedder:
    def __init__(self, model: str = "text-embedding-3-small"):
        from openai import AsyncOpenAI
        self.client, self.model, self.name = AsyncOpenAI(), model, f"openai:{model}"

    async def embed(self, texts):
        r = await self.client.embeddings.create(model=self.model, input=texts)
        return [d.embedding for d in r.data]


def get_embedder() -> Embedder:
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    use_openai = os.environ.get("OPENAI_API_KEY") and "api.openai.com" in base
    return OpenAIEmbedder() if use_openai else HashEmbedder()

def get_llm() -> LLM | None:
    return OpenAILLM() if os.environ.get("OPENAI_API_KEY") else None

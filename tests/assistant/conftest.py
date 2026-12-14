"""Fixtures for assistant tests: scripted fake LLM, real RAG + real MCP server in-process.

No test calls the Gemini API. The fake LLM plays back the tool calls a real model
would make, so we test everything around the model: retrieval, tools, auth,
confirmation, memory and failure handling.
"""

import hashlib
import math
import re
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.api.assistant import get_assistant_deps
from app.assistant.agent import AssistantDeps
from app.assistant.llm import LLMError, LLMResponse, ToolCall
from app.assistant.mcp_client import McpGateway
from app.assistant.mcp_server import build_server
from app.assistant.rag import KnowledgeBase
from app.main import app
from tests.helpers import acting_user_header

KB_DIR = Path(__file__).resolve().parents[2] / "data" / "support_assistant_rag_knowledge_base"
_STOP = {"the", "and", "for", "what", "your", "with", "that", "this", "are", "should", "how", "you"}


def call(name: str, **args) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(name=name, args=args)])


def say(text: str) -> LLMResponse:
    return LLMResponse(text=text)


class FakeLLM:
    """Plays back a script of responses and records what it was sent."""

    def __init__(self) -> None:
        self.script: list = []
        self.calls: list[dict] = []
        self.down = False

    def generate(self, system, messages, tools):
        if self.down:
            raise LLMError("LLM is down")
        if system.startswith("You maintain a short memory note"):
            return LLMResponse(text="SUMMARY: user discussed earlier issues.")
        self.calls.append({"system": system, "messages": list(messages), "tools": [t["name"] for t in tools]})
        if not self.script:
            return say("(no scripted reply)")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def embed(self, texts, kind):
        """Deterministic bag-of-words vectors: shared words -> similar vectors."""
        vectors = []
        for text in texts:
            vec = [0.0] * 256
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                if len(word) >= 3 and word not in _STOP:
                    vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % 256] += 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors

    def tool_results(self, call_index: int = -1) -> list[dict]:
        """Tool results the LLM was shown in a given generate() call."""
        results = []
        for m in self.calls[call_index]["messages"]:
            if m["role"] == "tool_results":
                results.extend(m["results"])
        return results


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def assistant(client, db_engine, fake_llm, tmp_path):
    factory = sessionmaker(bind=db_engine)
    deps = AssistantDeps(
        llm=fake_llm,
        kb=KnowledgeBase(
            fake_llm, kb_dir=str(KB_DIR), chroma_dir=str(tmp_path / "chroma"), min_score=0.25,
            embedding_label="fake",
        ),
        gateway=McpGateway(lambda user_id: build_server(user_id, factory)),
    )
    app.dependency_overrides[get_assistant_deps] = lambda: deps
    return deps


@pytest.fixture
def chat(client, assistant):
    def send(user, message="", session_id=None, confirm=None):
        body = {"message": message}
        if session_id:
            body["sessionId"] = session_id
        if confirm is not None:
            body["confirm"] = confirm
        response = client.post("/api/assistant/chat", headers=acting_user_header(user.id), json=body)
        assert response.status_code == 200, response.text
        return response.json()

    return send

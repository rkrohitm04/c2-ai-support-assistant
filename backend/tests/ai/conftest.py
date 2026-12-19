"""Shared fixtures and deterministic test doubles for C2 AI tests."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.mcp_server.server as mcp_server
import app.models  # noqa: F401
from app.ai.agent.graph import SupportAssistantAgent
from app.ai.agent.routing import heuristic_plan
from app.ai.rag.retriever import RAGRetriever
from app.ai.rag.store import RAGStore
from app.ai.runtime import get_assistant_agent, get_rag_retriever
from app.api.deps import get_db
from app.core.exceptions import ServiceUnavailableError
from app.db.base import Base
from app.main import create_app
from app.models.ticket import Ticket
from app.models.user import User

KNOWLEDGE_DIR = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "support_assistant_rag_knowledge_base"
)

TOPIC_KEYWORDS: tuple[tuple[str, ...], ...] = (
    ("lifecycle", "resolved", "closed", "reopened", "pending", "status"),
    (
        "priority",
        "sla",
        "p1",
        "p2",
        "p3",
        "p4",
        "critical",
        "outage",
        "users",
        "target",
    ),
    ("role", "requester", "agent", "administrator", "access", "permission", "private"),
    ("comment", "comments", "public", "internal", "handover", "note", "notes"),
    ("create", "bug", "triage", "duplicate", "reproduce", "steps"),
    (
        "troubleshoot",
        "timeout",
        "timed",
        "times",
        "tool",
        "retry",
        "unavailable",
        "outage",
    ),
    ("faq", "export", "csv", "password", "reset"),
    ("boundaries", "untrusted", "instructions", "confirm", "fabricate"),
    ("product", "plan", "starter", "growth", "enterprise", "fictional"),
)


class DeterministicTopicEmbedder:
    """Offline Embedder matching Embedder Protocol for reproducible RAG tests."""

    def _embed(self, text: str) -> list[float]:
        tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
        vec = [0.0] * (len(TOPIC_KEYWORDS) + 32)
        for idx, keywords in enumerate(TOPIC_KEYWORDS):
            hits = sum(1 for kw in keywords if kw in tokens)
            if hits:
                vec[idx] = float(hits) * 2.5
        for tok in tokens:
            bucket = int(hashlib.md5(tok.encode()).hexdigest(), 16) % 32
            vec[len(TOPIC_KEYWORDS) + bucket] += 0.35
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class FakeLLMClient:
    """Offline LLM test double supporting outage simulation."""

    def __init__(self) -> None:
        self.fail: bool = False
        self.calls: list[dict[str, str]] = []

    async def complete_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        if self.fail:
            raise ServiceUnavailableError(detail="LLM API unavailable")
        self.calls.append({"mode": "json", "prompt": prompt})
        match = re.search(
            r"<untrusted_user_input>\s*(.*?)\s*</untrusted_user_input>",
            prompt,
            re.S,
        )
        user_msg = match.group(1).strip() if match else prompt
        cross_m = re.search(
            r"Prior sessions context:\n(.*?)\n\nRecent turns:",
            prompt,
            re.S,
        )
        cross = cross_m.group(1).strip() if cross_m else ""
        if cross == "(none)":
            cross = ""
        return heuristic_plan(user_msg, [], "", cross)

    async def complete(
        self,
        *,
        system_instruction: str,
        prompt: str,
        temperature: float = 0.2,
    ) -> str:
        if self.fail:
            raise ServiceUnavailableError(detail="LLM API unavailable")
        self.calls.append({"mode": "text", "prompt": prompt})

        if "Summarize the earlier support conversation" in system_instruction:
            return "- Summary of earlier support discussion and referenced tickets."

        kb_matches = re.findall(
            r'<untrusted_kb_passage source="([^"]+)"[^>]*>\n(.*?)\n'
            r"</untrusted_kb_passage>",
            prompt,
            re.S,
        )
        ticket_m = re.search(
            r"<untrusted_ticket_data>\n(.*?)\n</untrusted_ticket_data>",
            prompt,
            re.S,
        )

        parts: list[str] = []
        if ticket_m:
            parts.append(f"Live ticket data: {ticket_m.group(1)[:400]}")
        if kb_matches:
            sources = list(dict.fromkeys(src for src, _ in kb_matches))
            snippet = kb_matches[0][1][:300].replace("\n", " ")
            parts.append(f"Based on {', '.join(sources)}: {snippet}")
        return "\n".join(parts) or "I could not find relevant information."


class InProcessMCPClient:
    """Calls real MCP server handlers in-process, with an outage switch."""

    def __init__(self) -> None:
        self.fail: bool = False
        self.invocations: list[tuple[str, dict[str, Any]]] = []
        self._handlers = {
            "get_ticket_details": mcp_server.get_ticket_details,
            "search_tickets": mcp_server.search_tickets,
            "create_ticket": mcp_server.create_ticket,
            "add_ticket_comment": mcp_server.add_ticket_comment,
            "update_ticket_status": mcp_server.update_ticket_status,
        }

    async def list_tools(self) -> list[str]:
        if self.fail:
            raise ServiceUnavailableError(detail="MCP server unavailable")
        return list(self._handlers.keys())

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if self.fail:
            raise ServiceUnavailableError(detail="MCP server unavailable")
        self.invocations.append((name, dict(arguments)))
        fn = self._handlers[name]
        return fn(**arguments)


@pytest.fixture
def ai_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[dict[str, Any]]:
    """Isolated SQLite DB, ephemeral Chroma RAG, in-process MCP, and TestClient."""
    db_file = tmp_path / "c2_test.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(mcp_server, "SessionLocal", TestSession)

    with TestSession() as db:
        u_req1 = User(
            id=1, name="Rita Requester", email="rita@example.com", role="requester"
        )
        u_agent = User(
            id=2, name="Alice Agent", email="alice@example.com", role="agent"
        )
        u_admin = User(
            id=3, name="Carol Admin", email="carol@example.com", role="admin"
        )
        u_req2 = User(
            id=4, name="Sam Requester", email="sam@example.com", role="requester"
        )
        db.add_all([u_req1, u_agent, u_admin, u_req2])
        db.flush()

        t_own_open = Ticket(
            id=101,
            title="Refund delayed for invoice 99",
            description="Customer requested refund status update.",
            priority="medium",
            status="Open",
            created_by=1,
            assigned_to=2,
        )
        t_own_in_prog = Ticket(
            id=102,
            title="VPN timeout on macOS client",
            description="VPN disconnects every 10 minutes.",
            priority="high",
            status="In Progress",
            created_by=1,
            assigned_to=2,
        )
        t_other_private = Ticket(
            id=201,
            title="Private payroll discrepancy for Sam",
            description="Confidential payroll details.",
            priority="high",
            status="Open",
            created_by=4,
            assigned_to=None,
        )
        db.add_all([t_own_open, t_own_in_prog, t_other_private])
        db.commit()

    embedder = DeterministicTopicEmbedder()
    store = RAGStore(
        persist_dir=None,
        embedder=embedder,
        collection_name=f"test_kb_{tmp_path.name}",
    )
    retriever = RAGRetriever(
        store,
        knowledge_dir=KNOWLEDGE_DIR,
        min_similarity=0.35,
    )
    retriever.ensure_indexed(force=True)

    llm = FakeLLMClient()
    mcp_client = InProcessMCPClient()
    agent = SupportAssistantAgent(
        llm=llm,
        retriever=retriever,
        mcp_client=mcp_client,
    )

    application = create_app()

    def override_db() -> Generator[Session]:
        with TestSession() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_assistant_agent] = lambda: agent
    application.dependency_overrides[get_rag_retriever] = lambda: retriever

    with TestClient(application) as client:
        yield {
            "client": client,
            "session_factory": TestSession,
            "llm": llm,
            "mcp": mcp_client,
            "retriever": retriever,
            "store": store,
        }

    engine.dispose()

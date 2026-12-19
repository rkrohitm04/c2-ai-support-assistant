"""Unit and integration tests for RAG chunking, retrieval, and memory."""

from __future__ import annotations

from typing import Any

import pytest

from app.ai.memory.service import MemoryService
from app.ai.rag.chunker import load_knowledge_base
from tests.ai.conftest import KNOWLEDGE_DIR


def test_chunker_excludes_readme_and_eval_and_preserves_tables() -> None:
    chunks = load_knowledge_base(KNOWLEDGE_DIR)
    sources = {c.source for c in chunks}

    assert "README.md" not in sources
    assert "10_rag_evaluation_questions.md" not in sources
    assert len(sources) == 9

    for chunk in chunks:
        meta = chunk.to_metadata()
        assert {"source", "document_type", "version", "synthetic"} <= set(meta)
        assert meta["synthetic"] is True

    sla_chunks = [c for c in chunks if c.source == "02_priority_and_sla.md"]
    assert sla_chunks
    sla_text = "\n".join(c.content for c in sla_chunks)
    assert "| P1 Critical |" in sla_text
    assert "| P4 Low |" in sla_text


@pytest.mark.parametrize(
    ("question", "expected_source"),
    [
        (
            "What is the difference between Resolved and Closed?",
            "01_ticket_lifecycle.md",
        ),
        ("What is the illustrative P1 response target?", "02_priority_and_sla.md"),
        (
            "Can a requester view another user's private ticket?",
            "03_roles_and_access.md",
        ),
        (
            "What is the difference between a public comment and internal note?",
            "04_comments_and_handover.md",
        ),
        (
            "What information should a bug ticket include?",
            "05_ticket_creation_and_triage.md",
        ),
        (
            "What should the assistant do if a tool times out?",
            ("06_troubleshooting.md", "08_assistant_boundaries.md"),
        ),
        (
            "Which fictional plan includes advanced access controls?",
            "09_fictional_products.md",
        ),
    ],
)
def test_rag_evaluation_pack_retrieval_hits(
    ai_env: dict[str, Any],
    question: str,
    expected_source: str | tuple[str, ...],
) -> None:
    retriever = ai_env["retriever"]
    result = retriever.retrieve(question)
    assert result.sufficient is True
    allowed = (
        (expected_source,) if isinstance(expected_source, str) else expected_source
    )
    assert any(src in result.sources for src in allowed)
    assert "<untrusted_kb_passage" in result.formatted_context


def test_rag_abstains_on_out_of_scope_query(ai_env: dict[str, Any]) -> None:
    retriever = ai_env["retriever"]
    result = retriever.retrieve(
        "What is the banana smoothie recipe for a retail grocery store?"
    )
    assert result.sufficient is False
    assert result.sources == []


@pytest.mark.asyncio
async def test_memory_summarization_and_isolation(ai_env: dict[str, Any]) -> None:
    session_factory = ai_env["session_factory"]
    with session_factory() as db:
        mem = MemoryService(db, summary_threshold=4)
        sess = mem.get_or_create_session(user_id=1)
        for i in range(6):
            role = "user" if i % 2 == 0 else "assistant"
            mem.append_message(sess, role, f"Turn {i} about refund ticket #101")

        async def fake_sum(prev: str, msgs: list[dict[str, str]]) -> str:
            return f"Summarized {len(msgs)} older turns about #101."

        summary = await mem.maybe_summarize(sess, fake_sum, keep_recent=2)
        assert summary is not None
        assert "101" in summary
        remaining = mem.get_recent_messages(sess.id, limit=10)
        assert len(remaining) == 2

        with pytest.raises(Exception, match="Access denied"):
            mem.get_session(user_id=4, session_id=sess.id)

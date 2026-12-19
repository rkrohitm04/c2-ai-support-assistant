"""High-level RAG retriever with similarity threshold and citation formatting."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.ai.rag.store import RAGStore, RetrievedChunk


@dataclass(frozen=True)
class RetrievalResult:
    """Filtered retrieval output used by the agentic workflow."""

    chunks: list[RetrievedChunk]
    sufficient: bool
    sources: list[str]
    formatted_context: str


class RAGRetriever:
    """Retrieves grounded KB passages and marks abstention when evidence is weak."""

    def __init__(
        self,
        store: RAGStore,
        *,
        knowledge_dir: Path | None = None,
        min_similarity: float = 0.35,
        top_k: int = 4,
    ) -> None:
        self._store = store
        self._knowledge_dir = knowledge_dir
        self._min_similarity = min_similarity
        self._top_k = top_k

    def ensure_indexed(self, *, force: bool = False) -> int:
        """Ingest the static knowledge directory if the vector store is empty."""
        if self._knowledge_dir is None:
            return self._store.count()
        return self._store.ingest_directory(self._knowledge_dir, force=force)

    def retrieve(self, query: str, *, top_k: int | None = None) -> RetrievalResult:
        """Retrieve relevant static KB chunks above the similarity threshold."""
        if self._store.count() == 0 and self._knowledge_dir is not None:
            self._store.ingest_directory(self._knowledge_dir)

        raw = self._store.query(query, top_k=top_k or self._top_k)
        filtered = [c for c in raw if c.score >= self._min_similarity]
        if not filtered:
            return RetrievalResult(
                chunks=[],
                sufficient=False,
                sources=[],
                formatted_context="",
            )

        sources = list(dict.fromkeys(c.source for c in filtered))
        passages = [
            (
                f'<untrusted_kb_passage source="{c.source}" '
                f'section="{c.section}" score="{c.score}">\n'
                f"{c.content}\n"
                "</untrusted_kb_passage>"
            )
            for c in filtered
        ]
        return RetrievalResult(
            chunks=filtered,
            sufficient=True,
            sources=sources,
            formatted_context="\n\n".join(passages),
        )

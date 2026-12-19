"""Vector store backed by ChromaDB and local Sentence Transformers embeddings."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import chromadb
from sentence_transformers import SentenceTransformer

from app.ai.rag.chunker import DocumentChunk, load_knowledge_base
from app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)

COLLECTION_NAME = "support_knowledge_base"


@dataclass(frozen=True)
class RetrievedChunk:
    """Scored knowledge-base passage returned from vector search."""

    chunk_id: str
    content: str
    source: str
    section: str
    document_type: str
    score: float


class Embedder(Protocol):
    """Protocol for text embedding providers (enables offline test doubles)."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    """Lazy-loaded local SentenceTransformer embedding wrapper."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2") -> None:
        self._model_name = model_name
        self._model: SentenceTransformer | None = None

    def _get_model(self) -> SentenceTransformer:
        if self._model is None:
            logger.info("Loading embedding model %s", self._model_name)
            self._model = SentenceTransformer(self._model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: Any = self._get_model().encode(texts, normalize_embeddings=True)
        return [[float(x) for x in row] for row in vectors.tolist()]

    def embed_query(self, text: str) -> list[float]:
        vector: Any = self._get_model().encode([text], normalize_embeddings=True)[0]
        return [float(x) for x in vector.tolist()]


class RAGStore:
    """Manages ingestion and cosine-similarity search over ChromaDB."""

    def __init__(
        self,
        *,
        persist_dir: Path | None = None,
        embedder: Embedder | None = None,
        collection_name: str = COLLECTION_NAME,
    ) -> None:
        self._persist_dir = persist_dir
        self._embedder: Embedder = embedder or SentenceTransformerEmbedder()
        self._collection_name = collection_name
        self._client: Any = None
        self._collection: Any = None

    def _get_collection(self) -> Any:
        if self._collection is not None:
            return self._collection
        try:
            if self._persist_dir is not None:
                self._persist_dir.mkdir(parents=True, exist_ok=True)
                self._client = chromadb.PersistentClient(path=str(self._persist_dir))
            else:
                self._client = chromadb.EphemeralClient()
            self._collection = self._client.get_or_create_collection(
                name=self._collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            return self._collection
        except Exception as exc:
            raise ServiceUnavailableError(
                detail="Knowledge base vector store is unavailable."
            ) from exc

    def count(self) -> int:
        """Return number of indexed chunks currently stored."""
        return int(self._get_collection().count())

    def ingest_chunks(self, chunks: list[DocumentChunk], *, force: bool = False) -> int:
        """Index chunks into ChromaDB (idempotent unless force=True)."""
        collection = self._get_collection()
        if not force and int(collection.count()) > 0:
            return int(collection.count())

        if force and int(collection.count()) > 0:
            self._client.delete_collection(self._collection_name)
            self._collection = self._client.get_or_create_collection(
                name=self._collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            collection = self._collection

        if not chunks:
            return 0

        embeddings = self._embedder.embed_documents([c.content for c in chunks])
        collection.upsert(
            ids=[c.chunk_id for c in chunks],
            documents=[c.content for c in chunks],
            metadatas=[c.to_metadata() for c in chunks],
            embeddings=embeddings,
        )
        logger.info("Indexed %s RAG chunks into %s", len(chunks), self._collection_name)
        return len(chunks)

    def ingest_directory(self, knowledge_dir: Path, *, force: bool = False) -> int:
        """Load Markdown files from knowledge_dir and ingest them."""
        chunks = load_knowledge_base(knowledge_dir)
        return self.ingest_chunks(chunks, force=force)

    def query(self, query_text: str, *, top_k: int = 4) -> list[RetrievedChunk]:
        """Search ChromaDB and return cosine-similarity ranked passages."""
        try:
            collection = self._get_collection()
            total = int(collection.count())
            if total == 0:
                return []
            q_vec = self._embedder.embed_query(query_text)
            raw: dict[str, Any] = collection.query(
                query_embeddings=[q_vec],
                n_results=min(top_k, total),
                include=["documents", "metadatas", "distances"],
            )
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            raise ServiceUnavailableError(
                detail="Knowledge base retrieval failed."
            ) from exc

        ids: list[str] = raw.get("ids", [[]])[0]
        docs: list[str] = raw.get("documents", [[]])[0]
        metas: list[dict[str, Any]] = raw.get("metadatas", [[]])[0]
        dists: list[float] = raw.get("distances", [[]])[0]

        results: list[RetrievedChunk] = []
        for cid, doc, meta, dist in zip(ids, docs, metas, dists, strict=False):
            similarity = max(0.0, 1.0 - float(dist))
            results.append(
                RetrievedChunk(
                    chunk_id=cid,
                    content=doc,
                    source=str(meta.get("source", "unknown")),
                    section=str(meta.get("section", "")),
                    document_type=str(meta.get("document_type", "guide")),
                    score=round(similarity, 4),
                )
            )
        results.sort(key=lambda item: item.score, reverse=True)
        return results

"""Singleton runtime providers for LLM, RAG retriever, MCP client, and Agent."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from app.ai.agent.graph import SupportAssistantAgent
from app.ai.llm import GeminiInteractionsClient
from app.ai.mcp_client import StdioTicketMCPClient
from app.ai.rag.retriever import RAGRetriever
from app.ai.rag.store import RAGStore, SentenceTransformerEmbedder
from app.core.config import get_settings


@lru_cache
def get_rag_retriever() -> RAGRetriever:
    """Return a cached RAGRetriever backed by persistent ChromaDB."""
    settings = get_settings()
    embedder = SentenceTransformerEmbedder(model_name=settings.embedding_model)
    store = RAGStore(
        persist_dir=Path(settings.chroma_persist_dir),
        embedder=embedder,
    )
    return RAGRetriever(
        store,
        knowledge_dir=Path(settings.rag_knowledge_dir),
        min_similarity=settings.rag_min_similarity,
    )


@lru_cache
def get_llm_client() -> GeminiInteractionsClient:
    """Return a cached Gemini Interactions API client."""
    settings = get_settings()
    return GeminiInteractionsClient(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        base_url=settings.gemini_api_base_url,
    )


@lru_cache
def get_mcp_client() -> StdioTicketMCPClient:
    """Return a cached MCP stdio client."""
    settings = get_settings()
    return StdioTicketMCPClient(
        database_url=settings.database_url,
        timeout_seconds=settings.mcp_timeout_seconds,
    )


@lru_cache
def get_assistant_agent() -> SupportAssistantAgent:
    """Return the compiled LangGraph SupportAssistantAgent."""
    return SupportAssistantAgent(
        llm=get_llm_client(),
        retriever=get_rag_retriever(),
        mcp_client=get_mcp_client(),
    )

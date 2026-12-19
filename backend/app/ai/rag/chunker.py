"""Markdown loader and section/table-aware chunker for the RAG knowledge pack."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

EXCLUDED_FILES = {"README.md", "10_rag_evaluation_questions.md"}
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass(frozen=True)
class DocumentChunk:
    """Single indexed knowledge-base chunk with required citation metadata."""

    chunk_id: str
    content: str
    source: str
    section: str
    document_type: str
    version: str = "1.0"
    synthetic: bool = True

    def to_metadata(self) -> dict[str, str | bool]:
        """Serialize metadata for Chroma storage."""
        return {
            "source": self.source,
            "section": self.section,
            "document_type": self.document_type,
            "version": self.version,
            "synthetic": self.synthetic,
        }


def infer_document_type(filename: str) -> str:
    """Infer a normalized document_type tag from the knowledge-pack filename."""
    lower = filename.lower()
    if "faq" in lower:
        return "faq"
    if "sla" in lower or "priority" in lower or "roles" in lower or "access" in lower:
        return "policy"
    if "boundaries" in lower or "instructions" in lower:
        return "instructions"
    if "product" in lower:
        return "product_info"
    return "guide"


def _split_preserving_tables(body: str, max_chars: int) -> list[str]:
    """Split oversized section bodies into blocks without breaking Markdown tables."""
    if len(body) <= max_chars:
        return [body]

    lines = body.splitlines()
    blocks: list[str] = []
    current: list[str] = []
    in_table = False

    for line in lines:
        is_table_line = line.lstrip().startswith("|")
        if is_table_line:
            in_table = True
            current.append(line)
            continue

        if in_table and not is_table_line:
            in_table = False
            blocks.append("\n".join(current).strip())
            current = []

        if not line.strip():
            if current:
                blocks.append("\n".join(current).strip())
                current = []
        else:
            current.append(line)

    if current:
        blocks.append("\n".join(current).strip())

    merged: list[str] = []
    buf = ""
    for block in blocks:
        if not block:
            continue
        candidate = f"{buf}\n\n{block}".strip() if buf else block
        if len(candidate) <= max_chars or not buf:
            buf = candidate
        else:
            merged.append(buf)
            buf = block
    if buf:
        merged.append(buf)
    return merged


def chunk_markdown(
    content: str,
    *,
    source: str,
    version: str = "1.0",
    max_chars: int = 1200,
) -> list[DocumentChunk]:
    """Split a Markdown document by headings while preserving table integrity."""
    lines = content.strip().splitlines()
    doc_title = source.removesuffix(".md")
    sections: list[tuple[str, list[str]]] = []
    current_heading = doc_title
    current_lines: list[str] = []

    for line in lines:
        match = HEADING_RE.match(line.strip())
        if match:
            level = len(match.group(1))
            heading_text = match.group(2).strip()
            if level == 1 and not sections and not current_lines:
                doc_title = heading_text
                current_heading = heading_text
                continue
            if current_lines:
                sections.append((current_heading, current_lines))
                current_lines = []
            current_heading = heading_text
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_heading, current_lines))

    doc_type = infer_document_type(source)
    chunks: list[DocumentChunk] = []
    idx = 0

    for section_title, section_lines in sections:
        body = "\n".join(section_lines).strip()
        if not body:
            continue
        for part in _split_preserving_tables(body, max_chars=max_chars):
            header = (
                f"# {doc_title}\n## {section_title}"
                if section_title != doc_title
                else f"# {doc_title}"
            )
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{source}::chunk_{idx}",
                    content=f"{header}\n{part}",
                    source=source,
                    section=section_title,
                    document_type=doc_type,
                    version=version,
                    synthetic=True,
                )
            )
            idx += 1

    return chunks


def load_knowledge_base(knowledge_dir: Path) -> list[DocumentChunk]:
    """Load and chunk all eligible Markdown files in the knowledge directory."""
    if not knowledge_dir.exists():
        msg = f"Knowledge base directory not found: {knowledge_dir}"
        raise FileNotFoundError(msg)

    chunks: list[DocumentChunk] = []
    for md_file in sorted(knowledge_dir.glob("*.md")):
        if md_file.name in EXCLUDED_FILES:
            continue
        text = md_file.read_text(encoding="utf-8")
        chunks.extend(chunk_markdown(text, source=md_file.name))
    return chunks

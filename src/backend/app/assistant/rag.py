"""RAG over the static knowledge pack: load -> chunk -> embed -> store -> retrieve.

Only policy / FAQ / how-to Markdown goes in here. Live tickets never do.

Run once after adding the API key:
    python -m app.assistant.rag
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from app.assistant.llm import LLMClient
from app.core.config import settings

# Not knowledge: the pack's own README and the list of evaluation questions.
# Indexing them would let test questions match themselves instead of a policy.
EXCLUDED_FILES = {"README.md", "10_rag_evaluation_questions.md"}
# Each pack document is one short topic (under 900 chars), so it stays whole.
# Longer sections are split at line boundaries.
MAX_CHUNK_CHARS = 1000
COLLECTION = "support_kb"


class KnowledgeBaseError(Exception):
    """The knowledge base could not be searched."""


@dataclass
class Chunk:
    id: str
    text: str
    source: str
    title: str
    score: float = 0.0


def _blocks(lines: list[str]) -> list[str]:
    """Group lines into blocks; a Markdown table stays together as one block."""
    blocks: list[str] = []
    table: list[str] = []
    for line in lines:
        if line.strip().startswith("|"):
            table.append(line)
            continue
        if table:
            blocks.append("\n".join(table))
            table = []
        if line.strip():
            blocks.append(line)
    if table:
        blocks.append("\n".join(table))
    return blocks


def chunk_markdown(text: str, source: str) -> list[Chunk]:
    """Split by heading, then pack lines into chunks of up to MAX_CHUNK_CHARS.

    Every chunk starts with its heading, so a chunk like "30 minutes" still says
    which policy it belongs to. Tables are never cut in half.
    """
    sections: list[tuple[str, list[str]]] = []
    title, body = source, []
    for line in text.splitlines():
        if re.match(r"^#{1,6}\s", line):
            if body:
                sections.append((title, body))
            title, body = line.lstrip("#").strip(), []
        else:
            body.append(line)
    if body:
        sections.append((title, body))

    chunks: list[Chunk] = []
    for sec_title, lines in sections:
        current = ""
        for block in _blocks(lines):
            if current and len(current) + len(block) > MAX_CHUNK_CHARS:
                chunks.append(_make_chunk(sec_title, current, source, len(chunks)))
                current = ""
            current = f"{current}\n{block}" if current else block
        if current:
            chunks.append(_make_chunk(sec_title, current, source, len(chunks)))
    return chunks


def _make_chunk(title: str, body: str, source: str, index: int) -> Chunk:
    return Chunk(id=f"{source}#{index}", text=f"# {title}\n{body}", source=source, title=title)


def load_chunks(kb_dir: str | Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(Path(kb_dir).glob("*.md")):
        if path.name not in EXCLUDED_FILES:
            chunks.extend(chunk_markdown(path.read_text(encoding="utf-8"), path.name))
    return chunks


class KnowledgeBase:
    """Chroma vector store + Gemini embeddings."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        kb_dir: str | None = None,
        chroma_dir: str | None = None,
        min_score: float | None = None,
        top_k: int | None = None,
        embedding_label: str | None = None,
    ) -> None:
        self.llm = llm
        self.kb_dir = kb_dir or settings.kb_dir
        self.chroma_dir = chroma_dir if chroma_dir is not None else settings.chroma_dir
        self.min_score = settings.rag_min_score if min_score is None else min_score
        self.top_k = top_k or settings.rag_top_k
        self.embedding_label = embedding_label or settings.gemini_embedding_model
        self._collection = None

    def _get_collection(self):
        if self._collection is None:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            cfg = ChromaSettings(anonymized_telemetry=False)
            if self.chroma_dir:
                client = chromadb.PersistentClient(path=self.chroma_dir, settings=cfg)
            else:  # in-memory, used by tests
                client = chromadb.EphemeralClient(settings=cfg)
            self._collection = client.get_or_create_collection(
                COLLECTION, metadata={"hnsw:space": "cosine"}
            )
        return self._collection

    def _fingerprint(self, chunks: list[Chunk]) -> str:
        digest = hashlib.sha256(self.embedding_label.encode())
        for c in chunks:
            digest.update(c.id.encode() + b"\0" + c.text.encode() + b"\0")
        return digest.hexdigest()

    def ingest(self, force: bool = False) -> int:
        """Embed and store all chunks. Skips work if nothing changed (saves quota)."""
        chunks = load_chunks(self.kb_dir)
        if not chunks:
            raise KnowledgeBaseError(f"No knowledge documents found in {self.kb_dir}")
        collection = self._get_collection()
        fingerprint = self._fingerprint(chunks)
        marker = collection.get(ids=["__fingerprint__"])
        if (
            not force
            and marker["ids"]
            and marker["metadatas"][0].get("fingerprint") == fingerprint
        ):
            return 0

        embeddings = self.llm.embed([c.text for c in chunks], "document")
        existing = collection.get()["ids"]
        if existing:
            collection.delete(ids=existing)
        collection.add(
            ids=[c.id for c in chunks],
            documents=[c.text for c in chunks],
            embeddings=embeddings,
            metadatas=[
                {
                    "source": c.source,
                    "title": c.title,
                    "document_type": "knowledge_base",
                    "synthetic": True,
                    "version": "1",
                }
                for c in chunks
            ],
        )
        # Marker row records what was indexed; its vector is a dummy.
        collection.add(
            ids=["__fingerprint__"],
            documents=[""],
            embeddings=[[1.0] + [0.0] * (len(embeddings[0]) - 1)],
            metadatas=[{"fingerprint": fingerprint, "document_type": "marker"}],
        )
        return len(chunks)

    def retrieve(self, query: str) -> list[Chunk]:
        """Top matching chunks. Empty list = nothing relevant (assistant must abstain)."""
        try:
            self.ingest()
            collection = self._get_collection()
            [vector] = self.llm.embed([query], "query")
            result = collection.query(
                query_embeddings=[vector],
                n_results=self.top_k,
                where={"document_type": "knowledge_base"},
            )
        except KnowledgeBaseError:
            raise
        except Exception as exc:
            raise KnowledgeBaseError(f"Knowledge base search failed: {exc}") from exc

        chunks: list[Chunk] = []
        for cid, doc, meta, dist in zip(
            result["ids"][0], result["documents"][0], result["metadatas"][0], result["distances"][0]
        ):
            score = 1.0 - float(dist)  # cosine distance -> similarity
            if score >= self.min_score:
                chunks.append(
                    Chunk(id=cid, text=doc, source=meta["source"], title=meta["title"], score=round(score, 3))
                )
        return chunks


if __name__ == "__main__":
    from app.assistant.llm import GeminiLLM

    count = KnowledgeBase(GeminiLLM()).ingest(force=True)
    print(f"Ingested {count} chunks into {settings.chroma_dir}")

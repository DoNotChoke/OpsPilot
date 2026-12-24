"""The search index in Postgres with pgvector."""

from collections.abc import Sequence
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from services.common.postgres import Postgres
from services.rag_mcp.documents import Document, Kind
from services.rag_mcp.embedding import DIMENSIONS, MODEL, Embedder
from services.rag_mcp.search import Match, best

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS documents (
    kind text NOT NULL,
    id text NOT NULL,
    title text NOT NULL,
    text text NOT NULL,
    fields jsonb NOT NULL,
    digest text NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE TABLE IF NOT EXISTS pieces (
    kind text NOT NULL,
    id text NOT NULL,
    position int NOT NULL,
    text text NOT NULL,
    words tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    embedding vector({DIMENSIONS}) NOT NULL,
    PRIMARY KEY (kind, id, position),
    FOREIGN KEY (kind, id) REFERENCES documents ON DELETE CASCADE
)"""
# Compares every piece: exact, and fast enough for thousands. The words of the question are joined
# by "or", since a question rarely has only words of the text.
COMPARE = """
WITH question AS (
    SELECT %s::vector AS embedding,
           regexp_replace(plainto_tsquery('english', %s)::text, '&|<[-0-9]+>', '|', 'g')::tsquery
               AS query,
           tsvector_to_array(to_tsvector('english', %s)) AS words
)
SELECT p.id,
       1 - (p.embedding <=> q.embedding),
       ts_rank_cd(p.words, q.query),
       (SELECT count(*) FROM unnest(q.words) AS word WHERE word = ANY(tsvector_to_array(p.words)))
           / greatest(cardinality(q.words), 1)::float
FROM pieces AS p CROSS JOIN question AS q
WHERE p.kind = %s"""


@dataclass(frozen=True)
class Found:
    """A document with its score."""

    id: str
    title: str
    text: str
    fields: dict[str, str]
    score: float


class Index:
    """Documents that can be searched."""

    def __init__(self, database_url: str, embedder: Embedder) -> None:
        """Use a database that has the extension `vector`."""
        self._db, self._embedder = Postgres(database_url, SCHEMA), embedder

    async def put(self, documents: Sequence[Document]) -> int:
        """Add new documents and replace changed ones; returns how many."""
        rows = await self._db.rows("SELECT kind, id, digest FROM documents")
        known = {(kind, id_): digest for kind, id_, digest in rows}
        digests = [f"{MODEL} {document.digest}" for document in documents]
        changed = [
            (document, digest)
            for document, digest in zip(documents, digests, strict=True)
            if known.get((document.kind, document.id)) != digest
        ]
        for document, digest in changed:
            vectors = await self._embedder.passages(document.pieces)
            key = (document.kind, document.id)
            async with self._db.connect() as db:  # one transaction: never half a document
                await db.execute("DELETE FROM documents WHERE kind = %s AND id = %s", key)
                await db.execute(
                    "INSERT INTO documents (kind, id, title, text, fields, digest)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    (*key, document.title, document.text, Jsonb(document.fields), digest),
                )
                for position, (piece, vector) in enumerate(
                    zip(document.pieces, vectors, strict=True)
                ):
                    await db.execute(
                        "INSERT INTO pieces (kind, id, position, text, embedding)"
                        " VALUES (%s, %s, %s, %s, %s)",
                        (*key, position, piece, str(vector)),
                    )
        return len(changed)

    async def keep_only(self, kind: Kind, ids: Sequence[str]) -> None:
        """Remove the other documents of a kind."""
        await self._db.rows(
            "DELETE FROM documents WHERE kind = %s AND id != ALL(%s) RETURNING id", kind, list(ids)
        )

    async def search(self, kind: Kind, question: str, k: int) -> list[Found]:
        """The best documents for a question; an empty list only if there are none."""
        vector = str(await self._embedder.query(question))
        rows = await self._db.rows(COMPARE, vector, question, question, kind)
        matches = best([Match(*row) for row in rows], k)
        found = await self._db.rows(
            "SELECT id, title, text, fields FROM documents WHERE kind = %s AND id = ANY(%s)",
            kind,
            [match.document for match in matches],
        )
        documents = {id_: (title, text, fields) for id_, title, text, fields in found}
        return [
            Found(match.document, *documents[match.document], score=round(match.score, 3))
            for match in matches
            if match.document in documents
        ]

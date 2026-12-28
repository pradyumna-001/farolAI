"""Client memory V1: structured facts with pgvector retrieval.

Facts are extracted deterministically from conversation turns
(preference/profile patterns in Portuguese) or added by the broker.
Retrieval ranks the client's facts by pgvector cosine distance to the
query embedding. The V1 embedding is a local hashed bag-of-words
(384-dim, accent-folded, stopword-filtered): no external provider,
fully deterministic, and replaceable by a provider embedding later
without schema change. It captures lexical overlap, not deep
semantics — recorded honestly as the V1 limit.
"""

import hashlib
import math
import re
import unicodedata
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import ClientFact, Conversation
from app.db.session import tenant_session

EMBEDDING_DIM = 384

_STOPWORDS = {
    "a",
    "o",
    "e",
    "de",
    "do",
    "da",
    "em",
    "no",
    "na",
    "que",
    "eu",
    "meu",
    "minha",
    "para",
    "com",
    "um",
    "uma",
    "os",
    "as",
    "se",
    "por",
    "ao",
    "à",
    "é",
    "sou",
    "estou",
    "tenho",
}

_EXTRACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("preference", re.compile(r"\bprefiro\b(.+)", re.IGNORECASE)),
    ("preference", re.compile(r"\bpode me chamar de\b(.+)", re.IGNORECASE)),
    ("profile", re.compile(r"\bmoro em\b(.+)", re.IGNORECASE)),
    ("profile", re.compile(r"\bmeu carro (?:é|eh)\b(.+)", re.IGNORECASE)),
    ("profile", re.compile(r"\btrabalho (?:com|de|como)\b(.+)", re.IGNORECASE)),
    ("profile", re.compile(r"\bmeu anivers[aá]rio (?:é|eh)\b(.+)", re.IGNORECASE)),
    ("preference", re.compile(r"\bn[aã]o gosto de\b(.+)", re.IGNORECASE)),
)


def _tokens(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return [
        token
        for token in re.findall(r"[a-z0-9]+", ascii_text)
        if token not in _STOPWORDS and len(token) > 1
    ]


def embed_text(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIM
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode()).digest()
        index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def extract_facts(body: str | None) -> list[tuple[str, str]]:
    """(kind, fact) pairs stated explicitly in one message."""
    if not body or "?" in body:
        return []  # questions state nothing; never extract them as facts
    facts: list[tuple[str, str]] = []
    for kind, pattern in _EXTRACTION_PATTERNS:
        match = pattern.search(body)
        if match:
            fact = body.strip().rstrip(".")
            if len(fact) <= 300:
                facts.append((kind, fact))
    return facts


async def remember_fact(
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    kind: str,
    fact: str,
    source: str = "conversation",
) -> bool:
    """Store one fact; False when it was already known."""
    async with tenant_session(tenant_id) as session:
        inserted = (
            await session.execute(
                pg_insert(ClientFact)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    client_id=client_id,
                    conversation_id=conversation_id,
                    kind=kind,
                    fact=fact,
                    source=source,
                    embedding=embed_text(fact),
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "client_id", "fact"])
                .returning(ClientFact.id)
            )
        ).scalar_one_or_none()
        return inserted is not None


async def extract_and_remember(conversation: Conversation, body: str | None) -> int:
    """Extract facts from a turn by a known client; return new count."""
    if conversation.client_id is None:
        return 0
    stored = 0
    for kind, fact in extract_facts(body):
        if await remember_fact(
            conversation.tenant_id,
            conversation.client_id,
            conversation.id,
            kind,
            fact,
        ):
            stored += 1
    return stored


async def retrieve_facts(
    tenant_id: uuid.UUID, client_id: uuid.UUID, query: str, limit: int = 5
) -> list[ClientFact]:
    """Client facts ranked by pgvector cosine distance to the query."""
    query_embedding = embed_text(query)
    async with tenant_session(tenant_id) as session:
        facts = list(
            await session.scalars(
                select(ClientFact)
                .where(
                    ClientFact.tenant_id == tenant_id,
                    ClientFact.client_id == client_id,
                    ClientFact.embedding.is_not(None),
                )
                .order_by(ClientFact.embedding.cosine_distance(query_embedding))
                .limit(limit)
            )
        )
        for fact in facts:
            session.expunge(fact)
        return facts


def facts_prompt_block(facts: list[ClientFact]) -> str:
    if not facts:
        return ""
    lines = "\n".join(f"- ({fact.kind}) {fact.fact}" for fact in facts)
    return f"\nFatos conhecidos sobre este cliente:\n{lines}"

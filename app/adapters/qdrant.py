"""Adapter over Qdrant (Settings.qdrant_url): upserts a ContextUnit +
GuardrailResult as one point, with the minimal payload from PRD §10.2.

Point ID: ContextUnit.id is a sha256 hex digest (T9's deterministic_id),
which Qdrant rejects as a point ID (it only accepts unsigned ints or UUIDs).
Verified against the installed qdrant-client (1.16.1): deriving a UUID from
the first 32 hex chars (uuid.UUID(hash[:32])) is deterministic (same
ContextUnit.id -> same UUID every time) and Qdrant accepts it — this is what
makes upsert() idempotent (same point ID overwrites, never duplicates).

SPEC_DEVIATION: PRD §10.2's payload also lists chat.name/is_group, senders,
source.first_timestamp/last_timestamp, urls, ticket_ids, guardrail.version
and extractor_version. None of those are available on T9's ContextUnit or
T11's GuardrailResult (both deliberately scoped narrower than the full PRD
payload), so the payload here is limited to the fields actually available:
schema_version, company, kind, title, summary, topics, chat.id,
source.message_ids, plus the optional media (T20) list when passed in.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from qdrant_client import QdrantClient

from app.config import Settings
from app.domain.contexts import ContextUnit
from app.domain.guardrail import GuardrailResult
from app.domain.messages import MessageEnvelope

SCHEMA_VERSION = 1


def point_id(unit: ContextUnit) -> str:
    return str(uuid.UUID(unit.id[:32]))


def build_payload(
    unit: ContextUnit,
    guardrail: GuardrailResult,
    media: list[dict] | None = None,
) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "company": unit.company,
        "kind": guardrail.kind,
        "title": guardrail.title,
        "summary": guardrail.summary,
        "topics": guardrail.topics,
        "chat": {"id": unit.chat_id},
        "source": {"message_ids": unit.message_ids},
    }
    if media:
        payload["media"] = media
    return payload


def ensure_context_collection(client: QdrantClient, collection_name: str, vector_size: int) -> None:
    """Lazy create, same reasoning as ensure_messages_collection() below:
    nothing else in the project creates collections, and with no guard here
    upsert() 404s (`Collection 'wpp_context' doesn't exist!`) on a fresh
    Qdrant instance or after a reset — which silently discarded every
    "index" decision from the guardrail (indistinguishable, pre-fix, from
    the 9router SSE-parsing bug that made everything go "discard" anyway;
    found only once that bug was fixed and contexts started actually trying
    to reach this upsert)."""
    if client.collection_exists(collection_name):
        return
    from qdrant_client.http.models import Distance, VectorParams
    client.create_collection(
        collection_name, vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE)
    )


def upsert(
    unit: ContextUnit,
    guardrail: GuardrailResult,
    vector: list[float],
    collection_name: str = "wpp_context",
    client: QdrantClient | None = None,
    media: list[dict] | None = None,
) -> None:
    client = client or QdrantClient(url=Settings().qdrant_url, timeout=30)
    ensure_context_collection(client, collection_name, len(vector))
    client.upsert(
        collection_name=collection_name,
        points=[{
            "id": point_id(unit),
            "vector": vector,
            "payload": build_payload(unit, guardrail, media=media),
        }],
    )

# ── wpp_messages (M4, T28): one point per message, always text ─────────────

MESSAGES_SCHEMA_VERSION = 1
_MESSAGE_ID_NAMESPACE = uuid.UUID("6f1d3c2e-4b7a-4e0f-9c11-7a2b5d8e9f01")

def messages_collection_for(contexts_collection: str) -> str:
    """`wpp_context` -> `wpp_messages`; a test collection `wpp_context_test_x`
    -> `wpp_messages_test_x`, so tests never touch the real messages layer."""
    if contexts_collection.startswith("wpp_context"):
        return "wpp_messages" + contexts_collection[len("wpp_context"):]
    return contexts_collection + "_messages"

def message_point_id(message_id: str) -> str:
    # message ids are opaque WhatsApp strings, not hashes -> uuid5, deterministic
    return str(uuid.uuid5(_MESSAGE_ID_NAMESPACE, message_id))

# Tokenizer 'multilingual' (o original) NAO indexa tokens puramente numericos:
# "43223713883", "421", "1245259" nunca casam no full-text -> o boost lexical
# da camada wpp_messages morre justo onde o dado e literal (CPF, protocolo,
# ID de proposta). Medido: 119/328 msgs (36%) tem numero isolado.
# 'word' + ascii_folding indexa numero E dobra acento (aniversario <-> aniversário).
_TEXT_TOKENIZER = "word"
_TEXT_INDEXED: set[str] = set()  # colecoes ja verificadas (evita GET por upsert)


def ensure_text_index(client: QdrantClient, collection_name: str) -> None:
    """Public: a busca tambem precisa do indice certo (o boost lexical de
    `search_messages` usa o full-text do Qdrant). Idempotente."""
    _ensure_text_index(client, collection_name)


def ensure_messages_collection(client: QdrantClient, collection_name: str, vector_size: int) -> None:
    """Lazy create (nothing else in the project creates collections) + payload
    indexes: full-text on `text` for exact words/ids, keyword on the fields
    the search filters on.

    Colecao ja existente com tokenizer antigo: o payload index e recriado
    (drop + create) — Qdrant reindexa os pontos, e sem isso o full-text
    continua cego pra numero."""
    from qdrant_client.http.models import (
        Distance, PayloadSchemaType, TextIndexParams, TextIndexType, TokenizerType, VectorParams,
    )
    if client.collection_exists(collection_name):
        _ensure_text_index(client, collection_name)
        return
    client.create_collection(
        collection_name, vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE)
    )
    client.create_payload_index(
        collection_name, "text",
        field_schema=TextIndexParams(
            type=TextIndexType.TEXT, tokenizer=TokenizerType(_TEXT_TOKENIZER),
            lowercase=True, ascii_folding=True,
        ),
    )
    for field_name in ("context_id", "chat.id", "day"):
        client.create_payload_index(collection_name, field_name, field_schema=PayloadSchemaType.KEYWORD)


def _ensure_text_index(client: QdrantClient, collection_name: str) -> None:
    """Garante que o indice full-text de `text` use o tokenizer que indexa
    numero. Idempotente: so mexe se o tokenizer atual for outro."""
    if collection_name in _TEXT_INDEXED:
        return
    schema = (client.get_collection(collection_name).payload_schema or {}).get("text")
    current = getattr(getattr(schema, "params", None), "tokenizer", None)
    current = getattr(current, "value", current)
    if current == _TEXT_TOKENIZER:
        _TEXT_INDEXED.add(collection_name)
        return
    from qdrant_client.http.models import (
        TextIndexParams, TextIndexType, TokenizerType,
    )
    if schema is not None:
        client.delete_payload_index(collection_name, "text", wait=True)
    client.create_payload_index(
        collection_name, "text",
        field_schema=TextIndexParams(
            type=TextIndexType.TEXT, tokenizer=TokenizerType(_TEXT_TOKENIZER),
            lowercase=True, ascii_folding=True,
        ),
        wait=True,
    )
    _TEXT_INDEXED.add(collection_name)

def upsert_messages(
    points: list[dict],
    collection_name: str = "wpp_messages",
    client: QdrantClient | None = None,
) -> None:
    """points: [{"message_id", "vector", "payload"}]. Idempotent by message_id."""
    if not points:
        return
    client = client or QdrantClient(url=Settings().qdrant_url, timeout=30)
    ensure_messages_collection(client, collection_name, len(points[0]["vector"]))
    client.upsert(
        collection_name=collection_name,
        points=[
            {"id": message_point_id(p["message_id"]), "vector": p["vector"], "payload": p["payload"]}
            for p in points
        ],
    )

def build_message_payload(msg: MessageEnvelope, text: str, context_id: str | None) -> dict:
    day = (
        datetime.fromtimestamp(msg.timestamp).date().isoformat()
        if msg.timestamp is not None else None
    )
    payload = {
        "schema_version": MESSAGES_SCHEMA_VERSION,
        "message_id": msg.message_id,
        "company": msg.company,
        "chat": {"id": msg.chat_id, "is_group": msg.is_group},
        "sender": {"id": msg.sender_id, "name": msg.sender_name},
        "timestamp": msg.timestamp,
        "day": day,
        "type": msg.type,
        "text": text,
        "quoted_message_id": msg.quoted_message_id,
        "context_id": context_id,  # None = unit discarded by the guard rail
        "media_ref": None,
    }
    if msg.has_media and msg.message_id:
        payload["media_ref"] = {
            "message_id": msg.message_id,
            "fetch_url": f"/api/v1/source/media/{msg.message_id}",
        }
    return payload

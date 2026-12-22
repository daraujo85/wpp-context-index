"""O indice full-text de `text` (wpp_messages) precisa indexar token
puramente numerico: o boost lexical da busca mora ali, e o dado literal
(CPF, protocolo, ID de proposta) e justamente um numero.

'multilingual' (tokenizer original) NAO indexa numero — medido: 119/328
mensagens (36%) tem numero isolado e o full-text era cego pra elas.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.adapters import qdrant


@pytest.fixture(autouse=True)
def _clear_index_cache():
    """O cache `_TEXT_INDEXED` e por processo: cada teste usa colecao nova
    pra nao depender da ordem de execucao."""
    qdrant._TEXT_INDEXED.clear()
    yield
    qdrant._TEXT_INDEXED.clear()


class _FakeClient:
    """Client fake: get_collection devolve o schema do payload index."""

    def __init__(self, tokenizer: str | None, has_text_index: bool = True):
        self.tokenizer = tokenizer
        self.has_text_index = has_text_index
        self.deleted: list[str] = []
        self.created: list[tuple[str, str]] = []

    def get_collection(self, name):
        schema = {}
        if self.has_text_index:
            schema["text"] = SimpleNamespace(
                params=SimpleNamespace(
                    tokenizer=SimpleNamespace(value=self.tokenizer)
                    if self.tokenizer
                    else None
                )
            )
        return SimpleNamespace(payload_schema=schema)

    def delete_payload_index(self, collection, field, wait=False):
        self.deleted.append(field)

    def create_payload_index(self, collection, field, field_schema=None, wait=False):
        tokenizer = getattr(field_schema, "tokenizer", None)
        self.created.append((field, getattr(tokenizer, "value", str(tokenizer))))


def test_migrates_legacy_multilingual_tokenizer_to_word():
    client = _FakeClient(tokenizer="multilingual")

    qdrant.ensure_text_index(client, "wpp_legacy")

    assert client.deleted == ["text"]
    assert client.created == [("text", "word")]


def test_keeps_index_untouched_when_tokenizer_already_word():
    client = _FakeClient(tokenizer="word")

    qdrant.ensure_text_index(client, "wpp_already_word")

    assert client.deleted == []
    assert client.created == []


def test_creates_index_when_collection_has_no_text_index():
    client = _FakeClient(tokenizer=None, has_text_index=False)

    qdrant.ensure_text_index(client, "wpp_no_index")

    assert client.deleted == []
    assert client.created == [("text", "word")]

"""A colecao de contextos (`wpp_context`) precisa ser criada antes do
primeiro upsert: nada mais no projeto cria colecao, entao num Qdrant novo
(ou depois de um reset) o upsert 404a
(`Collection 'wpp_context' doesn't exist!`) e a unit morre dentro do
`except Exception` do run() — o "index" do guardrail vira perda silenciosa,
indistinguivel do bug de parsing do 9router (que mandava tudo pra discard).

Mesma razao do `ensure_messages_collection()`, so que pra camada de resumo.
"""
from __future__ import annotations

from app.adapters import qdrant


class _FakeClient:
    def __init__(self, exists: bool):
        self.exists = exists
        self.created: list[tuple[str, int]] = []

    def collection_exists(self, name: str) -> bool:
        return self.exists

    def create_collection(self, name: str, vectors_config=None):
        self.created.append((name, vectors_config.size))
        self.exists = True


def test_creates_context_collection_when_missing():
    client = _FakeClient(exists=False)

    qdrant.ensure_context_collection(client, "wpp_context", 768)

    assert client.created == [("wpp_context", 768)]


def test_leaves_existing_context_collection_untouched():
    client = _FakeClient(exists=True)

    qdrant.ensure_context_collection(client, "wpp_context", 768)

    assert client.created == []

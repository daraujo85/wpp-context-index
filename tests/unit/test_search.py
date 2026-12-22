"""Unit tests for app.services.search.search — Qdrant client + inference.embed
mocked (fast, no network), covers the lexical-boost ranking logic in
isolation."""
from __future__ import annotations

from types import SimpleNamespace

import app.adapters.inference as inference_module
from app.services.search import band_for, search


def _point(id_, score, title="", summary="", topics=None):
    payload = {"title": title, "summary": summary, "topics": topics or [],
               "chat": {"id": "c1"}}
    return SimpleNamespace(id=id_, score=score, payload=payload)


class _FakeClient:
    def __init__(self, points):
        self._points = points

    def query_points(self, **kwargs):
        return SimpleNamespace(points=self._points)


def test_search_embeds_query_and_returns_results_sorted_by_score(monkeypatch):
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1, 0.2])
    client = _FakeClient([
        _point("p1", 0.5, title="Bug checkout"),
        _point("p2", 0.9, title="Deploy"),
    ])

    results = search("bug no checkout", client=client)

    assert [r.context_id for r in results] == ["p2", "p1"]
    assert results[0].title == "Deploy"


def test_search_never_calls_generative_inference(monkeypatch):
    called = {"classify": 0}
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1])

    def _fail_classify(*a, **kw):
        called["classify"] += 1
        raise AssertionError("search() must never call classify_and_extract")

    monkeypatch.setattr(inference_module, "classify_and_extract", _fail_classify)
    client = _FakeClient([_point("p1", 0.5, title="x")])

    search("query", client=client)

    assert called["classify"] == 0


def test_search_boosts_exact_ticket_id_match_over_semantic_only(monkeypatch):
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1])
    # semantically closer (higher raw score) but no ticket id in payload
    semantic_only = _point("p1", 0.95, title="Erro parecido", summary="algo relacionado")
    # lower raw score but has the exact ticket id ABC-123 in the title
    exact_match = _point("p2", 0.4, title="Bug ABC-123 no checkout")
    client = _FakeClient([semantic_only, exact_match])

    results = search("status do ABC-123", client=client)

    assert results[0].context_id == "p2"
    assert results[1].context_id == "p1"


def test_search_without_identifier_keeps_pure_semantic_order(monkeypatch):
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1])
    client = _FakeClient([
        _point("p1", 0.3, title="a"),
        _point("p2", 0.7, title="b"),
    ])

    results = search("pergunta qualquer sem identificador", client=client)

    assert [r.context_id for r in results] == ["p2", "p1"]


def test_band_thresholds_per_collection():
    # contextos: noise<0.69, weak<0.74, relevant<0.82, strong>=0.82
    assert band_for(0.60, "wpp_context") == "noise"
    assert band_for(0.72, "wpp_context") == "weak"
    assert band_for(0.78, "wpp_context") == "relevant"
    assert band_for(0.90, "wpp_context") == "strong"
    # mensagens tem faixas mais altas (cosseno de msg curta e mais ruidoso)
    assert band_for(0.68, "wpp_messages") == "noise"
    assert band_for(0.75, "wpp_messages") == "weak"
    assert band_for(0.80, "wpp_messages") == "relevant"
    assert band_for(0.90, "wpp_messages") == "strong"


def test_search_exposes_dense_score_and_band(monkeypatch):
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1])
    client = _FakeClient([
        _point("p1", 0.60, title="a"),
        _point("p2", 0.90, title="b"),
    ])

    results = search("q", client=client)

    by_id = {r.context_id: r for r in results}
    assert by_id["p1"].score_dense == 0.60
    assert by_id["p1"].band == "noise"
    assert by_id["p2"].score_dense == 0.90
    assert by_id["p2"].band == "strong"
    # score == dense quando nao ha boost lexical
    assert by_id["p1"].score == 0.60


def test_search_marks_exact_identifier_match_as_exact_band(monkeypatch):
    monkeypatch.setattr(inference_module, "embed", lambda text: [0.1])
    client = _FakeClient([_point("p2", 0.40, title="Bug ABC-123 no checkout")])

    results = search("status do ABC-123", client=client)

    assert results[0].band == "exact"
    assert results[0].score_dense == 0.40
    assert results[0].score > 1000

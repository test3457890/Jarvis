"""Focused tests for authenticated backend visual-event producers."""
from unittest.mock import patch

from jarvis import visual_events
from jarvis.__main__ import App


class Sink:
    cfg = {}
    memory = object()

    def __init__(self):
        self.events = []

    def emit(self, kind, data):
        self.events.append((kind, data))


def test_vitals_events_are_from_real_snapshot():
    sink = Sink()
    snapshot = {"cpu": {"percent": 12.5}, "memory": {"percent": 54}}
    with patch("jarvis.telemetry.snapshot", return_value=snapshot):
        assert App.vitals_operation(sink) == snapshot
    assert [card["value"] for _, card in sink.events] == [12.5, 54]
    assert all(kind == "visual_result" and card["provenance"] == "measured"
               for kind, card in sink.events)


def test_no_missing_or_out_of_range_measurements():
    assert visual_events.vitals_cards({"cpu": {"percent": None}, "memory": {"percent": 120}}) == []


def test_citation_event_is_stored_source_not_verified_claim():
    sink = Sink()
    citations = [
        {"title": "Component specification", "url": "https://example.org/spec", "apa": "Example citation"},
        {"title": "Unsafe", "url": "javascript:alert(1)"},
        {"title": "Private credential", "url": "https://user:pass@example.org"},
    ]
    with patch("jarvis.office_docs.list_citations", return_value=citations), \
         patch("jarvis.office_docs.query_knowledge_graph", return_value=[]), \
         patch("jarvis.office_docs.output_docs_dir", return_value="/tmp/jarvis"):
        result = App.office_operation(sink)
    assert result["citations"] == citations
    assert len(sink.events) == 1
    kind, card = sink.events[0]
    assert kind == "visual_result"
    assert card["provenance"] == "source-record"
    assert card["url"] == "https://example.org/spec"


def test_citations_are_bounded():
    citations = [{"title": "Entry", "url": "https://example.org"} for _ in range(25)]
    assert len(visual_events.citation_cards(citations)) == 5

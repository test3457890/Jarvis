"""Trusted local producers of bounded visual data. These events cannot authorize actions."""
from urllib.parse import urlsplit
from uuid import uuid4


def _id():
    return uuid4().hex


def vitals_cards(snapshot):
    """Only emit measurements present in the actual telemetry response."""
    if not isinstance(snapshot, dict):
        return []
    cards = []
    cpu = snapshot.get("cpu")
    mem = snapshot.get("memory")
    cpu_pct = cpu.get("percent") if isinstance(cpu, dict) else None
    ram_pct = mem.get("percent") if isinstance(mem, dict) else None
    for title, value in (("Local CPU load", cpu_pct), ("Local memory use", ram_pct)):
        if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 100:
            cards.append({"id": _id(), "kind": "progress", "title": title,
                          "value": round(value, 1), "provenance": "measured"})
    return cards


def citation_cards(citations):
    """A saved citation is a source record, never a verified factual claim."""
    if not isinstance(citations, list):
        return []
    cards = []
    for citation in citations[:5]:
        if not isinstance(citation, dict):
            continue
        title, url = str(citation.get("title") or "").strip(), str(citation.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                continue
        except ValueError:
            continue
        if not title or len(title) > 160 or len(url) > 2048:
            continue
        description = str(citation.get("apa") or title).strip()[:5000]
        cards.append({"id": _id(), "kind": "source", "title": title, "url": url,
                      "text": description, "provenance": "source-record"})
    return cards

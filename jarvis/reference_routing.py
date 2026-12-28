"""Bounded, deterministic reference routing. Plans only; no task or access grant."""
import argparse
import json

# These are route identifiers, not source contents, credentials or organization URLs.
TOPICS = {
    "writing": ("jarvis", ("writing",), False),
    "accessibility": ("jarvis", ("accessibility",), False),
    "technical": ("tuki", ("development",), True),
    "updater": ("tuki", ("updater",), True),
    "finance": ("scrooge", ("finance",), True),
    "cap": ("cap_ai", ("civil-air-patrol",), True),
    "school": ("tuki", ("erau-academics",), True),
    "cyber-team": ("tuki", ("cyber-team",), True),
    "wellness": ("wellbeing", ("wellbeing",), True),
    "health": ("wellbeing", ("wellbeing",), True),
    "orchestration": ("tuki", ("orchestration",), True),
}
DESTINATIONS = ("local", "chatgpt", "claude", "gemini", "meta-ai", "antigravity", "other")
EXTERNAL_PUBLIC_TOPICS = {"writing", "accessibility", "technical"}


def plan(topic, *, scope="", destination="local"):
    if topic not in TOPICS or destination not in DESTINATIONS:
        raise ValueError("Select a known topic and destination; do not guess from dictated text.")
    if not isinstance(scope, str) or len(scope) > 60 or any(ord(c) < 32 for c in scope):
        raise ValueError("Invalid local scope.")
    assistant, routes, needs_scope = TOPICS[topic]
    if destination == "local" and needs_scope and not scope.strip():
        raise ValueError("Choose the exact applicable local project scope before routing.")
    if destination != "local" and (topic not in EXTERNAL_PUBLIC_TOPICS or scope):
        raise PermissionError("External routing is blocked for scoped or protected topics. Use local review.")
    return {
        "kind": "reference-route-plan",
        "topic": topic,
        "assistant": assistant,
        "routes": list(routes),
        "scope": scope,
        "destination": destination,
        "execution": "none",
        "next_step": (
            "Verify the routes in the owner-approved manifest; explicitly select the local scope "
            "and preview the approved reference before using it."
            if destination == "local" else
            "Use the platform bootstrap and manually review a non-sensitive task packet. "
            "Do not assume the destination has access to the private reference."
        ),
    }


def cli(argv):
    p = argparse.ArgumentParser(prog="jarvis route", description=__doc__)
    p.add_argument("topic", choices=TOPICS)
    p.add_argument("--scope", default="")
    p.add_argument("--destination", choices=DESTINATIONS, default="local")
    args = p.parse_args(argv)
    try:
        print(json.dumps(plan(args.topic, scope=args.scope, destination=args.destination), indent=2))
        return 0
    except (ValueError, PermissionError) as exc:
        print(f"Route blocked: {exc}")
        return 1

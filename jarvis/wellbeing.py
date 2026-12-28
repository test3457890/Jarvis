"""Local, non-clinical, fixed-text wellness and appointment preparation cards.

No open-ended conversation, diagnosis, tracking, inference, persistent notes,
network request or automatic crisis monitoring. The user chooses a card.
"""
import argparse
from . import config, domains

CRISIS = (
    "If you or someone else may be in immediate danger, contact local emergency services now. "
    "In the United States, call 911 for immediate danger; call or text 988 for crisis support "
    "(https://988lifeline.org/get-help/). If possible, reach out to someone you trust. "
    "This tool cannot monitor you or contact anyone."
)
CARDS = {
    "grounding": (
        "Pause somewhere safe. Notice a few things you can see, hear or feel. "
        "Let your breathing be comfortable. You can stop whenever you want. "
        "If you prefer, reach out to a trusted person."
    ),
    "overwhelmed": (
        "Take a moment to pause. Choose one small thing that matters right now. "
        "You can set aside the rest, take a break, or ask a trusted person for help. "
        "No need to solve everything at once."
    ),
    "reflection": (
        "Consider privately: What am I feeling? What would help me feel supported? "
        "Who could I talk with? You do not need to type or record your answers."
    ),
    "appointment": (
        "For a healthcare visit, consider preparing your main concern, when it began, "
        "questions you want to ask, and any medicines or allergies to discuss with your clinician. "
        "Keep notes in a private place you control. Do not put medical records into shared reference sync."
    ),
    "questions": (
        "Consider asking your clinician: What are my options? What should I watch for? "
        "When should I seek further help? How can I follow up? "
        "Ask them to explain anything that is unclear."
    ),
    "crisis": CRISIS,
}
NOTICE = "Non-clinical self-support only. Not a therapist, healthcare provider, or substitute for professional care."


def card(cfg, name, *, consent=False):
    if name not in CARDS:
        raise ValueError("Choose a listed card. Do not enter personal health details.")
    # Crisis contact information is always available, even in Lockdown. No data access.
    if name != "crisis":
        if consent is not True:
            raise PermissionError("Explicit one-use consent is required.")
        session_cfg = {**cfg, "domain_permissions": {**(cfg.get("domain_permissions") or {}), "health": True}}
        domains.check_domain_access(session_cfg, "health", write=False)
    return NOTICE + "\n\n" + CARDS[name]


def cli(argv):
    p = argparse.ArgumentParser(prog="jarvis wellbeing", description=__doc__)
    p.add_argument("card", choices=CARDS)
    p.add_argument("--consent", action="store_true", help="one-use permission; never saved")
    args = p.parse_args(argv)
    try:
        print(card(config.load(), args.card, consent=args.consent))
        return 0
    except PermissionError as exc:
        print(f"Wellbeing card blocked: {exc}")
        return 1

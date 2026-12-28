"""Scrooge Financial Project Isolation: strict boundary enforcement across accounting categories and memory."""
from __future__ import annotations

from typing import Any

from . import secure

ISOLATED_FINANCIAL_CATEGORIES = frozenset({
    "personal_finance",
    "freelance_income",
    "digital_product_sales",
    "software_projects",
    "approved_business_expenses",
    "paper_trading_portfolios",
    "protected_principal",
    "tax_reserves",
})

NON_FINANCIAL_ISOLATED_DOMAINS = frozenset({
    "cap",
    "civil_air_patrol",
    "university",
    "employment",
    "medical",
    "shared_ai_memory",
    "collective_memory",
    "cloud_reference_sync",
})


def validate_category_transfer(
    *,
    source_category: str,
    target_category: str,
    owner_authorized: bool = False,
) -> dict[str, Any]:
    """Prevent unauthorized movement of funds or records between isolated categories."""
    src = str(source_category or "").strip().lower()
    dst = str(target_category or "").strip().lower()
    if src in NON_FINANCIAL_ISOLATED_DOMAINS or dst in NON_FINANCIAL_ISOLATED_DOMAINS:
        secure.audit("scrooge_isolation_violation_blocked", {"src": src, "dst": dst})
        raise PermissionError(
            f"Blocked: cannot mix financial records with isolated domain '{src if src in NON_FINANCIAL_ISOLATED_DOMAINS else dst}'."
        )
    if src not in ISOLATED_FINANCIAL_CATEGORIES or dst not in ISOLATED_FINANCIAL_CATEGORIES:
        raise ValueError("Source and target must be valid isolated financial categories.")
    if src == "protected_principal" and dst != "protected_principal":
        secure.audit("scrooge_principal_transfer_blocked", {"src": src, "dst": dst})
        raise PermissionError("Blocked: protected_principal cannot be moved into risk-bearing or expense categories.")
    if not owner_authorized:
        raise PermissionError("Cross-category financial record movement requires explicit owner authorization.")
    return {"allowed": True, "source_category": src, "target_category": dst}

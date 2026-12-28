# JARVIS: Scrooge Phase 4 — MicroBusiness and Service Intelligence

Dependent extension built on `feat/scrooge-phase-3` (`a23d32d81a0f5f7aeb555baa886757b7e0a59649`).

## 1. Modules Added

| Module | File | Responsibility |
|---|---|---|
| Scrooge MicroBusiness | `jarvis/scrooge_microbusiness.py` | 11-step supervised workflow, Creative/Business/Technical/Digital Restoration workflows, 6 predefined + custom Productized Service Packages, zero-cost experiments, profitability stopping rules, marketplace ToS/AI/anti-bot verification |
| Scrooge Digital Asset Licensing & Micro-Software | `jarvis/scrooge_assets.py` | Multi-customer licensing metadata, commercial-rights/AI-disclosure checks, protected-reproduction blocks, micro-software repo ownership/US-model checks |
| Scrooge Demand & Retention | `jarvis/scrooge_demand.py` | Permitted customer demand research (no restricted scraping), owner-approved personalized outreach/retention drafts (no bulk spam, no auto-charge, no fake reviews) |
| Scrooge Sentinel Guard | `jarvis/scrooge_sentinel_guard.py` | Pre-delivery Sentinel check for PII, credentials, confidential records, malicious/macro files, exposed internal paths, unauthorized IP, customer impersonation, and Pillow EXIF metadata stripping |

## 2. Safeguards & Stopping Rules

- **Zero-Default Spending**: External spending defaults to `$0.00` via Treasury Guard; proposals with cost > `$0.00` are blocked without explicit owner approval.
- **No Autonomous External Actions**: Scrooge never signs contracts, publishes service packages, accepts orders, submits deliverables, or sends bulk outreach.
- **Restricted Records**: CAP (`CAPR`), university-restricted, employer-confidential, and medical records are blocked from digital restoration and deliverables.
- **Stopping Rules**: `evaluate_stopping_rule` recommends pausing unprofitable or below-threshold services and never increases spending to recover losses.
- **Marketplace Policy**: New marketplaces remain disabled until ToS, AI-use policy, and owner approval are verified; anti-bot bypass is strictly prohibited.

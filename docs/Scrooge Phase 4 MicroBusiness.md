# JARVIS: Scrooge Phase 4 — MicroBusiness and Service Intelligence

Dependent extension built on `feat/scrooge-phase-3`.

## 1. Modules Added

| Module | File | Responsibility |
|---|---|---|
| Scrooge MicroBusiness | `jarvis/scrooge_microbusiness.py` | 11-step supervised workflow, Creative/Business/Technical/Digital Restoration workflows, 6 predefined + custom Productized Service Packages, zero-cost experiments, profitability stopping rules, marketplace ToS/AI/anti-bot verification |
| Scrooge Digital Asset Licensing & Micro-Software | `jarvis/scrooge_assets.py` | Multi-customer licensing metadata, commercial-rights/AI-disclosure checks, protected-reproduction blocks, micro-software repo ownership/US-model checks |
| Scrooge Demand & Retention | `jarvis/scrooge_demand.py` | Permitted customer demand research (no restricted scraping), owner-approved personalized outreach/retention drafts (no bulk spam, no auto-charge, no fake reviews) |
| Scrooge Sentinel Guard | `jarvis/scrooge_sentinel_guard.py` | Pre-delivery Sentinel check for PII, credentials, confidential records, malicious/macro files, exposed internal paths, unauthorized IP, customer impersonation, and removal of image metadata |

## 2. Safeguards & Stopping Rules

- **Zero-Default Spending**: External spending defaults to `$0.00` via Treasury Guard; a proposal is blocked when its estimated cost does not fit the limits. Spending needs its own approval.
- **No Autonomous External Actions**: Scrooge never signs contracts, publishes service packages, accepts orders, submits deliverables, or sends bulk outreach.
- **Restricted Records**: CAP (`CAPR`), university-restricted, employer-confidential, and medical records are blocked from digital restoration and deliverables.
- **Stopping Rules**: `evaluate_stopping_rule` recommends pausing unprofitable or below-threshold services and never increases spending to recover losses.
- **Marketplace Policy**: New marketplaces remain disabled until the terms and AI policy are checked and the owner enters the passphrase; anti-bot bypass is strictly prohibited.
- **Owner Statements**: Claims such as "authorized" or "owner approved" count only with the owner passphrase. See [Owner control](Scrooge%20Treasury%20Guard.md#6-owner-control).
- **Image Cleaning**: Removes EXIF, text, and colour profiles from still PNG, JPEG, and WEBP images. Palette colours, transparency, and orientation stay. JPEG and WEBP images are compressed again. Wide-gamut photos can look slightly different without their colour profile. Animated images are refused.

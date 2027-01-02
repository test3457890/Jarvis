# JARVIS: Scrooge AI 2.0

Comprehensive local-first income generation, investment intelligence, business operations, and regulatory compliance architecture for JARVIS Money Mode.

## 1. Architecture (14 Logical Modules)

| Logical Module | Implementation | Responsibility |
|---|---|---|
| Scrooge Core | `jarvis/scrooge.py` | Central DB init, legacy ledger/paper-trading compatibility, 9-step supervised workflow, dashboard state |
| Scrooge Markets | `jarvis/scrooge_markets.py` | Versioned market/instrument allowlist, US default research/sim, foreign approval gate, high-risk blocks |
| Scrooge Opportunity Intelligence | `jarvis/scrooge_opportunities.py` | Decimal scoring engine, compliance disqualification, bug bounty scope validation |
| Scrooge Creative Studio | `jarvis/scrooge_creative.py` | Local-first creative staging, provenance, QC checks, PC Health thermal/battery pause |
| Scrooge Freelance | `jarvis/scrooge_freelance.py` | Candidate platform registry (ToS/automation/AI/IP), verified listing ingestion |
| Scrooge Digital Products | `jarvis/scrooge_products.py` | Candidate marketplace registry, IP/confidentiality guardrails, staged listing prep |
| Scrooge Business | `jarvis/scrooge_business.py` | Active projects, zero-default spending limits, Decimal break-even analysis |
| Scrooge Accounting | `jarvis/scrooge_accounting.py` | Decimal ledger, duplicate-payment prevention, projected vs verified separation |
| Scrooge Tax Assistant | `jarvis/scrooge_tax.py` | Local tax obligation tracking, conservative reserve estimation (no auto-file/pay) |
| Scrooge Compliance | `jarvis/scrooge_compliance.py` | Authoritative sources (OFAC, SEC, FINRA, CFTC, IRS, FTC, BIS, FinCEN, ESMA), sanctions screening, tamper-evident policy |
| Scrooge Fraud Prevention | `jarvis/scrooge_fraud.py` | Scam/phishing/contract/attachment checks, non-executable quarantine |
| Scrooge Risk Management | `jarvis/scrooge_risk.py` | Operational modes, prompt-injection defense, deterministic risk scoring |
| Scrooge Approval Center | `jarvis/scrooge_approvals.py` | Single-use exact-action SHA-256 owner approvals with expiration and no blanket approvals |
| Scrooge Audit & Recovery | `jarvis/scrooge_audit.py` | Hash-chained Scrooge audit log, SQLite checkpoints/rollback, cloud-sync privacy isolation |

## 2. Operational Modes

- **Offline Mode** (default): Local analysis, local creative staging, paper trading, zero external network access.
- **Research Mode**: Requires `allow_internet_tools=True`; read-only discovery and compliance/market research; no external submissions.
- **Assisted Production Mode**: Local deliverable drafting, QC, and listing prep; no automatic publication.
- **Supervised Execution Mode**: Requires `allow_internet_tools=True` and single-use exact-action owner approval; deterministic compliance gate enforced; no real-money execution.
- **Lockdown Mode**: Immediately blocks external/financial operations, revokes pending/approved unused authorizations, and preserves audit logs.

## 3. Compliance, Threat Model & Approval Workflow

1. Scrooge cannot modify `scrooge_policy.json`. Without a file, the built-in policy applies. Any other policy needs the owner's signature. See [Owner control](Scrooge%20Treasury%20Guard.md#6-owner-control).
2. External websites, listings, client messages, and downloaded files are treated as untrusted inputs and scanned for prompt injection and fraud indicators.
3. Sanctions screening checks entity identity, jurisdiction, beneficial ownership (OFAC 50% rule), and transaction restrictions; any match or uncertainty triggers a hold and human review.
4. Expired, missing, or contradictory compliance records block affected external actions.
5. Approvals bind to an exact SHA-256 `action_hash` (action type, recipient, platform, amount, data shared, payload, and for spending also the category, project, and purpose) and expire automatically. Blanket approvals are rejected. The complete action is stored and shown, including risks and payload. Approving needs the owner passphrase.

## 4. Approved Market Policy & Financial Permissions

- **Read-only financial domain**: Live brokerage order placement, bank transfers, automatic purchases, automatic withdrawals, automatic subscription enrollment, and automatic tax filing/payments are **disabled and prohibited**.
- **Markets**: US equities, US Treasuries, eligible US corporate bonds, non-leveraged ETFs, and mutual funds are eligible for **research and paper-trading simulation** by default. European and other foreign markets require individual owner approval. Unknown markets/jurisdictions are denied by default.
- **Disabled instruments**: Margin, leverage, short selling, options, futures, and cryptocurrency trading are disabled by default.
- **Spending controls**: All external spending limits (`daily`, `monthly`, `per_project`, `software_subscription`, `external_api`, `advertising`, `cloud_computing`, `marketplace_fee`) default to `$0.00`. Spending adds up per day, month, category, and project, and is reserved before use.

## 5. Accounting, Tax & Opportunity Scoring

- All monetary calculations use `decimal.Decimal` quantized to `0.01`.
- Duplicate payments are blocked via unique `idempotency_key` constraints.
- Projected revenue, pending invoices, received payments, and verified profit are tracked separately.
- Opportunity scoring calculates `Net profit = Revenue - Platform fees - Production costs - Other expenses`, separates tax reserves, computes `Effective hourly income = Net profit / Total time invested`, and disqualifies any opportunity with a compliance failure or fraud flag.

## 6. Creative Production, IP & Privacy Controls

- Deliverables remain in `APP_DIR/scrooge_staging` until owner-approved.
- Intensive creative workloads pause automatically when PC Health reports thermal limits (`>=84°C`), battery constraints, or Lockdown.
- Confidential, university-restricted, Civil Air Patrol (`CAPR`), client, and unverified GitHub projects are blocked from commercialization.
- Restricted data (`financial`, `medical`, `university`, `civil_air_patrol`, `client`, `cybersecurity`) is blocked from synchronization to Google Drive, OneDrive, Dropbox, or unauthorized external AI providers.

## 7. Capability Status & Known Limitations

| Capability | Status | Notes |
|---|---|---|
| Local accounting, Decimal ledger, CSV export | **Implemented** | Local SQLite only |
| Paper-trading simulation & margin/break-even | **Implemented (Simulated)** | No live market data or brokerage execution |
| Deterministic compliance, sanctions, fraud & injection gates | **Implemented** | Automated screening is not legal advice |
| Single-use exact-action Approval Center & hash-chained audit | **Implemented** | Integrated with Lockdown & Arbiter KILL |
| Local creative staging & PC Health throttling | **Implemented** | Pillow thumbnails + QC metadata |
| Live platform APIs (Upwork, Fiverr, Etsy, Gumroad, etc.) | **Pending Owner Authorization** | Candidate platforms only; no automated scraping or CAPTCHA bypass |
| Live brokerage orders, bank transfers, auto tax filing | **Disabled / Prohibited** | Excluded by design in this development phase |
| Reference repos (`Preset-instructions`, `update-program`) | **Inaccessible in sandbox** | Private repos not accessible to current GitHub integration token |

## 8. Testing & Emergency Shutdown

- Run `python3 -m pytest -q` (includes `tests/test_scrooge_2_0.py`, `tests/test_nonnegotiable_policy.py`, `tests/test_scrooge_search_and_media.py`).
- Run `cargo test --manifest-path rust/jarvis-core/Cargo.toml` and `python3 -m jarvis security-audit`.
- Emergency shutdown: click **Stop & Lockdown** in `#scrooge-panel` or call `scrooge.activate_scrooge_lockdown(mem, cfg)`.

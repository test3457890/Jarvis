# JARVIS: Scrooge Treasury Guard and Intelligence Verification

Extension to Scrooge AI 2.0 focused on capital protection, financial circuit breakers, statement reconciliation, market data reliability, and intelligence verification.

## 1. Subsystem Architecture

| Subsystem | Module | Responsibility |
|---|---|---|
| Scrooge Treasury Guard | `jarvis/scrooge_treasury.py` | Read-only custody representations, owner contribution tracking, no-debt policy, 8-step financial waterfall, tamper-evident treasury policy |
| Scrooge Capital Protection Engine | `jarvis/scrooge_capital.py` | Strict Principal Protection vs simulation-only Limited Risk Capital, deposit-adjusted HWM, profit locking, atomic reservations |
| Scrooge Financial Circuit Breaker | `jarvis/scrooge_circuit_breaker.py` | Persistent 9-state machine (`DISABLED` .. `CRITICAL_LOCKDOWN` / `RECOVERY_REVIEW`), equity thresholds, reboot-persistent kill switch |
| Scrooge Market Intelligence | `jarvis/scrooge_market_intel.py` | Public keyless data sources, OSS software evaluation, quote reliability classification, stress simulation |
| Scrooge Intelligence Verification | `jarvis/scrooge_intel_verify.py` | Independent claim verification, syndication deduplication, fake-news/manipulation detection, SSRF protection |
| Scrooge Fraud Detection | `jarvis/scrooge_fraud.py` | Scam, phishing, contract, attachment, and financial misinformation checks |
| Scrooge Financial Reconciliation | `jarvis/scrooge_reconciliation.py` | `Decimal` statement reconciliation; auto-triggers `FINANCIAL_FREEZE` on mismatch |
| Scrooge Financial Recovery | `jarvis/scrooge_recovery.py` | Owner-only post-freeze/kill-switch recovery workflow; Scrooge cannot unlock itself |

## 2. Capital Protection & Financial Waterfall

- **Read-Only Custody**: JARVIS never acts as a bank, brokerage, or crypto exchange, never stores actual money, and never creates crypto wallets. FDIC/SIPC protections apply only to institution failure per statutory limits, never investment losses.
- **Waterfall Priority**:
  1. Outstanding liabilities & obligations
  2. Protected owner principal
  3. Required tax reserves
  4. Refund & chargeback reserves
  5. Owner-defined safety buffer
  6. Additional protected realized profits
  7. Approved operating capital
  8. Eligible investment capital (`max(0, settled_cash - reserves_and_obligations)`)
- **Limitations**: Ledger designations alone do not protect funds that remain exposed to market risk. Stop-loss orders, diversification, and software controls do not guarantee principal protection.

## 3. Financial Circuit Breaker & Kill Switch

- **States**: `DISABLED`, `PAPER_TRADING`, `MONITORING`, `NORMAL_REVIEW`, `CAUTION`, `RESTRICTED`, `FINANCIAL_FREEZE`, `CRITICAL_LOCKDOWN`, `RECOVERY_REVIEW`.
- **Illustrative Thresholds** ($500 principal / $800 peak equity): `$775` early warning (`CAUTION`), `$750` (`RESTRICTED`), `$700` (`FINANCIAL_FREEZE`), `$600` (`CRITICAL_LOCKDOWN` + revoke pending approvals), `<= $500` capital protection incident.
- **Persistence & Recovery**: State is persisted in SQLite and `APP_DIR/scrooge_kill_switch`. Terminating Scrooge does not cancel external broker orders; the owner must review external accounts directly. Recovery requires verified reconciliation, investigation notes, Sentinel security posture check, market data review, compliance review, and explicit owner authorization.

## 4. Market Data Licensing, OSS Evaluation & Fake News Defense

- **Public Keyless Sources**: SEC EDGAR (`data.sec.gov`), FRED, Federal Reserve, BLS, US Treasury, OFAC, ECB, ESMA. Paid data budget defaults to `$0.00`.
- **OSS Evaluation**: `yfinance`, `OpenBB`, `Lean`, `backtrader`, `FinRL` are documented in `OSS_SOFTWARE_EVALUATION`; none are auto-installed, and none provide free licensed real-time trading data.
- **Reliability Classes**: `VERIFIED_REALTIME`, `DELAYED`, `END_OF_DAY`, `HISTORICAL`, `SIMULATED`, `STALE`, `UNVERIFIED`, `UNAVAILABLE`. Delayed quotes cannot be labeled `VERIFIED_REALTIME`; stale/malformed/missing prices are rejected without fabrication.
- **Verification**: Syndicated copies are deduplicated by upstream source hash; unverified or contradictory claims block dependent actions.

## 5. Future Live Financial Integration Proposal (Not Implemented)

Live trading and real-money execution remain **disabled** in this phase. Any future live integration requires:
1. Selecting a regulated US brokerage with official supported APIs (e.g., OAuth2/scoped API keys stored in DPAPI `secrets.bin`).
2. Starting with read-only account permissions and licensed market data feeds.
3. Account-level hard limits (cash-only, no margin/leverage, no ACH/wire authority).
4. Independent security review (Sentinel + Arbiter + external audit), financial regulatory review, and explicit owner authorization.
5. Broker-side kill switches, automated reconciliation, and documented incident response/recovery procedures.

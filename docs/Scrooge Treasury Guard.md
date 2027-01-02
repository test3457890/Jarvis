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
- **Persistence & Recovery**: The state is kept in SQLite and in the files `scrooge_freeze` and `scrooge_kill_switch`. Automatic checks can only make it stricter. Better equity, a later freeze, a restart, or an older backup does not end a freeze. Stopping Scrooge does not cancel orders at a broker, so the owner must check external accounts directly. Section 6 explains recovery.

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

## 6. Owner Control

A request cannot prove who sent it. Flags such as `owner_authorized` are refused. Owner actions need the owner passphrase.

### Set up the passphrase

1. Open a terminal on the computer that runs JARVIS.
2. Run `python -m jarvis owner-setup`.
3. Enter a passphrase of at least 12 characters, twice.
4. Write down the recovery key. It is shown once.
5. Keep the recovery key away from the computer.

`owner-change` replaces the passphrase. `owner-reset` uses the recovery key.

### What needs the passphrase

- Approving an action, changing a spending limit, or ending a freeze
- Restoring a Scrooge checkpoint or recording an owner withdrawal
- Lowering the protected floor, or monetizing a GitHub project
- Changing or resetting a policy, or stating that tests and reviews passed

Denying an action and freezing never need it.

### End a freeze

1. Find and fix the cause.
2. Reconcile every account again. Recovery stays blocked while the latest reconciliation of an account failed.
3. Turn off JARVIS Lockdown if it is on.
4. In Money Mode, open Advanced View and choose **Financial Recovery (end a freeze)**.
5. Set the three review statements to `true`, and write your investigation notes.
6. Enter the owner passphrase and click **Run local action**.

All open approvals are withdrawn. Ask for new ones. No approval can be requested during a Lockdown or a freeze. A request that was still being prepared when one began is refused too, even if it is over by then.

### Policies

- Without a policy file, the strict built-in policy applies.
- A changed policy carries the owner's Ed25519 signature. Only the passphrase opens the signing key.
- A missing, damaged, swapped, or older policy blocks financial actions. The dashboard shows the problem.
- **Reset the treasury policy** or **Reset the compliance policy** repairs it. The refused files are kept.
- No policy can turn on live trading, borrowing, margin, or automatic transfers, deposits, or withdrawals.

### Spending limits

- Nothing is paid. The records count planned or simulated spending.
- Every limit starts at $0.00. A purchase needs room in the daily total, the monthly total, and its own category.
- An amount is reserved before use, in one database transaction. Two requests cannot use the same room.
- An unclear result stays reserved until someone closes it.

### Limits of this protection

- It does not stop a program that already runs as your operating system user. Such a program can change JARVIS itself.
- Moving the clock or time zone forward while JARVIS runs does not start a new day or month. After a restart, JARVIS has to believe the computer's clock. Every reservation still needs its own owner approval.
- Approval details are stored in the local database without extra encryption. On macOS and Linux only your user can read the file. On Windows your user folder protects it. The details are removed 30 days after a request expires. The hash, type, amount, and dates stay.

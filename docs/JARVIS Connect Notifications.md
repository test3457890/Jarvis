# JARVIS Connect: Secure Remote Notifications

JARVIS Connect is the centralized, outbound-only notification gateway shared by **Sentinel**, **Scrooge**, **TUKI**, **Watchdog**, **PC Health**, **JARVIS**, and **Arbiter** (`jarvis/notifications.py`).

## 1. Core Principles

- **Local by Default**: Defaults to `local_desktop` notifications (works offline, zero cost, zero external transmission). All external providers remain disabled until explicitly enabled, configured with credentials in encrypted storage, paired with an owner-verified recipient, and tested with a real manually approved test message.
- **One Shared Gateway**: All seven assistants route through `NotificationGateway` rather than separate network clients.
- **Strictly Outbound-Only**: `INBOUND_COMMANDS_ENABLED = False`. Incoming WhatsApp, Telegram, or SMS messages can **never** execute commands, approve financial transactions, or modify administrative settings. Any future interactive remote-control capability requires an independent security review.
- **Official APIs Only**: Never uses unofficial WhatsApp Web automation, session scraping, or modified clients.

## 2. Supported Providers (Verified 2026)

| Provider ID | Official Service | Payment Required | API Token | Business Account | Hosted Service | Default Monthly Budget |
|---|---|---|---|---|---|---|
| `local_desktop` | Local OS / HUD Desktop Notifications | No | No | No | No (Local) | N/A |
| `whatsapp_cloud` | Official WhatsApp Business Cloud API (Meta Graph API v21.0) | **Yes** (per delivered proactive utility template; Meta Oct 1, 2026 policy grants 1,000 free customer-initiated service replies/month per number, while proactive business-initiated templates require Meta Business Portfolio, pre-approved templates, and payment method) | Yes (Bearer token) | Yes (Meta Business Portfolio / WABA) | Yes | **\$0.00** |
| `ntfy_authenticated` | Authenticated ntfy (HTTPS private topics only) | Free self-hosted; paid plans on hosted `ntfy.sh` for reserved/private topics | Yes (Bearer access token) | No | Yes (self-hosted or `ntfy.sh`) | \$0.00 |
| `telegram_bot` | Official Telegram Bot API (`sendMessage` only) | No (free within ~1 msg/s per chat / ~30 msg/s overall; verified Dec 2026) | Yes (BotFather token) | No | Yes | \$0.00 |
| `approved_email` | Existing Approved Email (SMTP over TLS port 465) | No (uses owner's existing email account) | Yes (SMTP app password) | No | Yes | \$0.00 |
| `authorized_sms` | Optional Authorized SMS (Twilio Programmable SMS REST API) | **Yes** (~US\$0.0083/segment + carrier fees + ~\$1.15/mo number + recurring US A2P 10DLC campaign fee \$2–\$15/mo; verified 2026) | Yes (Account SID + Auth Token) | Yes (US A2P 10DLC / Trust Hub) | Yes | **\$0.00** |

JARVIS **never** purchases messaging credits or activates subscriptions automatically (`AUTO_PURCHASE_CREDITS = False`, `AUTO_ACTIVATE_SUBSCRIPTIONS = False`).

## 3. Priorities, Quiet Hours, Deduplication & Circuit Breakers

- **Priorities**: `critical`, `high`, `normal`, `daily_summary`, `silent_log`.
- **Quiet Hours**: Configurable start/end hours (e.g., 22:00–07:00) defer non-critical alerts (`deferred_quiet_hours`), with optional `critical` bypass.
- **Deduplication**: Deterministic SHA-256 deduplication suppresses repeated alerts within `connect_dedup_window_seconds` (default 900s) as `suppressed_duplicate`.
- **Rate Limits & Failure Circuit Breaker**: Per-provider hourly rate limits (`connect_rate_limit_per_hour`, default 20/hr), bounded retries (max 2), and an automatic 30-minute circuit breaker after 3 consecutive provider failures prevent runaway notifications or costs.

## 4. Privacy Protection & Destination Validation

Before any external message is sent, `sanitize_external_notification()` inspects title and body for:
- Social Security numbers
- Passwords and passphrases
- API keys, tokens, and private keys
- Bank account/routing/IBAN and payment card details
- Private financial balances
- Medical records / PHI
- Confidential organizational information
- Unredacted security logs / stack traces

When detected, the sensitive payload is withheld and replaced with a concise privacy-safe directive instructing the owner to open JARVIS locally.

Destinations must be private and authenticated:
- Publicly readable `ntfy` topics and unreserved `ntfy.sh` topics are rejected.
- Public Telegram `@channels` and broadcast groups are rejected (verified private numeric `chat_id` only).
- All external endpoints require HTTPS and pass through `jarvis/net.py`'s fail-closed allowlist (respecting Offline Mode and Lockdown).

## 5. Dashboard & Honest Delivery Statuses

Open **Connect** (`#notifications-panel` / `/api/notifications`) in the loopback HUD to:
- View and toggle providers with transparent payment/token/business/hosted badges.
- Register, verify (one-time code), and revoke owner-approved recipients.
- Send manually approved test notifications.
- Choose which of the 7 assistants can send alerts.
- Configure quiet hours, inspect delivery history (`queued`, `accepted`, `delivered`, `failed`, `unverified`, `suppressed_duplicate`, `deferred_quiet_hours`, `blocked_policy`), and click **Disable all external notifications**.

> **Live Delivery Honesty**: Automated tests use mocked transports and never send external messages during CI. External notification providers remain marked `UNVERIFIED` until the owner configures encrypted credentials, verifies a recipient, and completes a real manually approved test message that succeeds.

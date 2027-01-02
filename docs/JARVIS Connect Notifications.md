# JARVIS Connect: Secure Remote Notifications

JARVIS Connect is the centralized, outbound-only notification gateway shared by **Sentinel**, **Scrooge**, **TUKI**, **Watchdog**, **PC Health**, **JARVIS**, and **Arbiter** (`jarvis/notifications.py`).

## 1. Core Principles

- **Local by Default**: Defaults to `local_desktop` notifications (works offline, zero cost, zero external transmission). All external providers remain disabled until explicitly enabled, configured with credentials in encrypted storage, paired with an owner-verified recipient, and approved with a live test (section 6).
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

### Saving a Service Login

Run this yourself in a terminal. It asks for the owner passphrase, hides what you type, and saves it encrypted:

```
python -m jarvis connect-credentials                       list the services and what is saved
python -m jarvis connect-credentials whatsapp_cloud        save a login
python -m jarvis connect-credentials whatsapp_cloud --remove
```

The services are `whatsapp_cloud`, `ntfy_authenticated`, `telegram_bot`, `approved_email` and `authorized_sms`. Saving a login does not turn a service on. A changed login voids earlier live tests. `approved_email` uses the same login as direct email in `python -m jarvis setup`. This needs Windows, because saved logins are encrypted with the Windows account.

## 3. Priorities, Quiet Hours, Deduplication & Circuit Breakers

- **Priorities**: `critical`, `high`, `normal`, `daily_summary`, `silent_log`.
- **Quiet Hours**: Configurable start/end hours (e.g., 22:00–07:00) hold non-critical alerts (`deferred_quiet_hours`), with optional `critical` bypass. A held alert stays in the delivery history and is not sent later.
- **Deduplication**: Deterministic SHA-256 deduplication suppresses repeated alerts within `connect_dedup_window_seconds` (default 900s) as `suppressed_duplicate`.
- **Rate Limits & Failure Circuit Breaker**: Per-provider hourly rate limits (`connect_rate_limit_per_hour`, default 20/hr), retries (max 2) only when the connection was never made, and an automatic 30-minute circuit breaker after 3 consecutive provider failures prevent runaway notifications or costs.

## 4. Privacy Protection & Destination Validation

The title and body that an assistant writes stay on this computer. They are cleaned of credentials, SSNs, and card or bank numbers before they are stored, logged, or shown.

An outside service gets only a fixed message from `EXTERNAL_TEMPLATES` in `jarvis/notifications.py`. A template has no free text. Its values are words from a short list or a number from 0 to 99, and anything else is refused. The default is a general notice such as "Sentinel has a high priority notice for you. Open JARVIS on your computer." The delivery history shows exactly what was sent. Every possible message fits one paid SMS segment.

Provider replies and error texts are never stored, logged, or shown, because they can repeat the message, a credential, or a live-test code. JARVIS keeps only its own description and the HTTP or SMTP status number.

Recipient addresses are encrypted for the current Windows account. Addresses saved as plain text by earlier versions are encrypted at the next start, or removed where encryption is not available. Revoking a recipient deletes the address.

Enabling a provider, changing its budget or price, and adding an outside recipient need the owner passphrase (`python -m jarvis owner-setup`).

Destinations must be private and authenticated:
- Publicly readable `ntfy` topics and unreserved `ntfy.sh` topics are rejected.
- Public Telegram `@channels` and broadcast groups are rejected (verified private numeric `chat_id` only).
- All external endpoints require HTTPS and pass through `jarvis/net.py`'s fail-closed allowlist (respecting Offline Mode and Lockdown).

## 5. Dashboard & Honest Delivery Statuses

Open **Connect** (`#notifications-panel` / `/api/notifications`) in the loopback HUD to:
- View and toggle providers with transparent payment/token/business/hosted badges.
- Register, pair, live test, and revoke owner-approved recipients.
- Send a local desktop test.
- Choose which of the 7 assistants can send alerts.
- Configure quiet hours, inspect delivery history (`queued`, `accepted`, `delivered`, `failed`, `unverified`, `suppressed_duplicate`, `deferred_quiet_hours`, `blocked_policy`), and click **Disable all external notifications**.

## 6. Live Test Approval

Ordinary external notifications are blocked until the owner approves the recipient with a live test:

1. Register the recipient and confirm the pairing code. The HUD shows this code, so it does not prove that messages arrive.
2. Select **Send live test** and confirm. This sends one real message with an eight-character code. A paid provider may charge for it, and it counts toward the budget.
3. Enter the code from that message. JARVIS never shows it and stores only a slow salted hash. It works for 30 minutes and allows 5 attempts.

The approval covers the exact destination, recipient options, credentials, sender, server, and template that were tested. Changing any of them blocks ordinary messages until a new live test. The stored approval is a salted scrypt fingerprint, not a copy of the credentials. Approvals from before this check existed are not accepted.

## 7. Spending, Retries, and Unclear Results

- JARVIS reserves the cost before sending, in one database transaction with the budget, rate limit, and duplicate checks. Simultaneous sends, including from a second JARVIS process, cannot pass the budget together.
- A missing, negative, or malformed budget counts as $0.00.
- The built-in prices are US estimates. Messages outside the US and Canada are blocked until `connect_cost_per_message_usd` is set for that provider. A higher owner-set price replaces the estimate. Provider invoices are the final record of cost.
- Every SMS fits one paid segment.
- `failed` means that the provider did not take the message. The reserved cost is returned.
- `unverified` means that the message may have been sent, for example after a timeout, a server error, or an unreadable reply. It is not sent again and stays charged. Check the provider before you send it yourself.
- If JARVIS stops during a send, the message is marked `unverified` at the next start and stays charged.

> **Live Delivery Honesty**: Automated tests use mocked transports and never send external messages during CI. External providers remain marked `UNVERIFIED` until the owner completes a live test.

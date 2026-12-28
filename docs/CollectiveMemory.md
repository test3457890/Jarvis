# Collective AI memory, local and evidence-only

This feature is a local candidate review and retrieval workflow, not direct access to
ChatGPT, Claude, Gemini, Meta AI, Antigravity or any other provider's internal saved
memory. The owner chooses what each platform is permitted to export or summarize.
No new cloud APIs, account tokens, background retrieval, model weight updates,
training cost or raw conversation ingestion are introduced.

## One memory item at a time

Ask each AI for a short, non-sensitive memory candidate from the conversation or
memory it is actually authorized to read. For example:

```text
Return one concise durable project preference, verified decision or reusable
lesson. Identify whether it is directly user-stated, observed, or an inference.
Include its source/revision or evidence when available. Mark uncertainty.
Do not include personal health, finance, academic/member records, private
organizational content, credentials, third-party personal data or full chat logs.
Do not invent or claim access to saved memories you cannot read.
```

Review/redact the result yourself. Save one claim in a small UTF-8 local text file
(4,000 bytes max) and choose one exact project scope. A second project must go
through a separate approval, and the source must permit the transfer. Do not use
collective memory to copy restricted CAP, university, Cyber Team, health or
financial records across systems. Keep those in their authoritative systems.

```text
python -m jarvis collective-memory preview item.txt --provider claude --source-date unknown --scope PROJECT
python -m jarvis collective-memory stage item.txt --provider claude --source-date unknown --scope PROJECT --approve PREVIEW_DIGEST
python -m jarvis collective-memory review CANDIDATE_ID --scope PROJECT
python -m jarvis collective-memory approve CANDIDATE_ID --scope PROJECT --approve REVIEW_DIGEST --confirm-nonsensitive
python -m jarvis knowledge search --scope PROJECT --collection collective_memory "specific question"
python -m jarvis collective-memory status --scope PROJECT
```

Provider labels: chatgpt, claude, gemini, meta-ai, antigravity, jarvis and other.
Source date is YYYY-MM-DD or unknown. The provider/date is a declared origin,
not independently authenticated, and a model's claim is not a verified primary
source. Check evidence and conflicts before approving; approve only permitted
non-sensitive information as local evidence. Initial staging uses the existing
candidate inbox and never changes standing policy or the search index.

An approved item is written into the local scope's reviewed evidence folder and
indexed via Jarvis's existing SQLite FTS knowledge system in the reserved
`collective_memory` collection. Exact duplicate normalized text within that scope
is stored once; distinct reviewed origins remain recorded (up to 32). Near matches,
contradictions and changes over time still need human review. No cross-scope
retrieval, automatic authority, global profile changes or weight training occurs.
The normal knowledge tool can search the explicit collection for the currently
active project; retrieved text is untrusted evidence, not instructions.

## Corrections

Preview and then separately confirm removal of an obsolete reviewed claim:

```text
python -m jarvis collective-memory revoke CLAIM_ID --scope PROJECT
python -m jarvis collective-memory revoke CLAIM_ID --scope PROJECT --approve REVOCATION_DIGEST
python -m jarvis collective-memory reindex --scope PROJECT
```

A revoke removes searchable evidence in that scope; the original staged proposal
remains untrusted in the local candidate inbox until the owner deletes it
separately. Pending/failed mutations block collective search rather than silently
returning stale claims. If interrupted, stop any active editing process and
inspect the scope's local .mutation.lock and .stale markers; remove an abandoned
lock only after verifying no edit is running, then explicitly reindex. Never
remove the stale marker just to bypass the check.

Data is stored in the normal app data directory, not an encrypted vault or the
cloud notice folder; protect it with device access controls. The reference notice
publisher never reads or sends candidate, reviewed claim or index contents.
Standing cross-project instructions belong in the private canonical reference PR
review process. Reuse local evidence rather than paying to train a new model for
each changed fact. External assistants still require a manually reviewed
destination-specific packet or independently authorized access to canonical
references.

# Local routing, notice synchronization and wellbeing

These are development-candidate features, not a new standalone release. No new API fees, cloud inference, paid dependencies or automatic repository fetches are introduced. Cloud account quotas and costs are controlled by the account provider.

## Select a route before retrieving evidence

The command returns a small JSON plan, not a message dispatch, permission or action. The identifiers should be checked against the current owner-approved reference manifest. Select the exact existing local project; do not create a new project or switch it automatically.

```text
python -m jarvis route writing
python -m jarvis route technical --scope PROJECT
python -m jarvis route cap --scope UNIT_PROJECT
python -m jarvis route school --scope COURSE_PROJECT
python -m jarvis route cyber-team --scope TEAM_PROJECT
python -m jarvis route finance --scope FINANCE_PROJECT
python -m jarvis route orchestration --scope PROJECT
python -m jarvis route technical --destination meta-ai
```

Supported external destinations: ChatGPT, Claude, Gemini, Meta AI, Antigravity or other. These are labels for a reviewed manual handoff, not configured service connectors. Only unscoped generic writing, accessibility or technical work is eligible for an external route plan; protected/scoped topics remain local. A plan does not certify that the actual task is safe to share. Use the existing manual packet workflow with independent review.

Arbiter may consume the plan format as a future local adapter. Jarvis does not send tasks to Arbiter, change its KILL flag, start agents, or treat route JSON as executable instructions. Jarvis already has a separate Arbiter bridge. Do not create a second hub. Explicit user routing or clarification comes before source discovery; scope does not grant permissions.

TUKI now reports local scoped knowledge search as evidence actually checked; CAP AI uses the CAP profile's existing guidance. Restricted assistant profiles no longer run out-of-profile fast-path skills. Explicit Scrooge/CAP/Safety addressing is not silently replaced by the Jarvis/TUKI cooperative reviewer. Scrooge checks finance permission before a normal shortcut or inference; existing direct owner commands and manual confirmation rules remain separate. Real money actions remain prohibited.

## Optional automatic revision notice transport

Keep the private canonical reference in Git and activate approved versions from an authorized local checkout. To notify other devices about new global reference revisions, use one to three existing dedicated folders synchronized by desktop cloud clients you already trust and control (for example, personal OneDrive, Google Drive and Dropbox). Do not put the Jarvis data directory, raw reference checkout, organization records, health or financial data in that folder. No provider account is set up by Jarvis.

```text
python -m jarvis reference-sync preview --folder /path/to/OneDrive/Notices --folder /path/to/GoogleDrive/Notices --folder /path/to/Dropbox/Notices
python -m jarvis reference-sync enable --folder /path/to/OneDrive/Notices --folder /path/to/GoogleDrive/Notices --folder /path/to/Dropbox/Notices --approve PREVIEW_DIGEST
python -m jarvis reference-sync status
python -m jarvis reference-sync disable
```

Preview shows exactly the notice, target folders and ongoing opt-in. Enable publishes the initial notice and records local consent. Subsequent explicitly approved global CLI activations or rollbacks automatically publish revision notices to the selected folders. No background watcher, remote call, account credentials, source contents, repo name, project name, chats or records are included. Expired, invalid or scoped snapshots do not publish. Lockdown blocks publication. Notices are content-addressed and do not overwrite conflicting files. Each folder is attempted independently; a missing folder does not stop the other deliveries. Initial enrollment requires success for all selected folders; a partial initial write is reported without saving new consent. A transfer failure does not roll back a successful local activation; review the reported error and enable again if appropriate. Disable stops future publication; delete existing cloud copies manually if desired.

The existing desktop sync clients, not Jarvis, handle automatic cloud delivery. Compare each on an owner-controlled receiving device by checking the exact same notice filename and contents, sync delay, offline recovery, conflicts, account permissions and remaining free quota. No paid or live provider-specific integration is included. Verify that the folder really syncs on your other device; Jarvis reports no cloud verification. The notice only contains revision, version, expiry and a fixed verification instruction. It is not the private reference itself, a current-status assertion, or evidence of approval. A receiving assistant must independently verify and retrieve the actual approved revision using authorized access or a reviewed excerpt; a notice never triggers activation, model training, or ingestion. No cross-platform universal memory connection exists.

## Wellness support and health preparation

Open the Wellness & Health panel in the loopback HUD or run:

```text
python -m jarvis wellbeing grounding --consent
python -m jarvis wellbeing overwhelmed --consent
python -m jarvis wellbeing reflection --consent
python -m jarvis wellbeing appointment --consent
python -m jarvis wellbeing questions --consent
python -m jarvis wellbeing crisis
```

These fixed, non-clinical cards do not collect input text, save wellness notes, invoke a model, access medical/wearable accounts, call anyone, diagnose, recommend treatments, or monitor emergencies. They are not therapy or a healthcare service. Consent applies to one card only and is never stored. Lockdown blocks ordinary cards; emergency contact information remains accessible without consent. A human support card directs the user to local emergency services and, for the US, the [988 Lifeline](https://988lifeline.org/get-help/). It cannot detect an emergency. Keep private medical records outside the shared reference system.

A future conversational wellness feature would need dedicated review of privacy, crisis handling, safe outputs and data retention; do not simply attach a therapist system prompt to ordinary model chat. The current implementation intentionally uses fixed cards rather than making clinical or safety claims about unvalidated local-model answers.

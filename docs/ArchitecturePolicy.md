# Architecture policy upgrade

The owner requires six non-negotiable rules and five verification gates in AGENTS.md.
This branch builds a separate implementation from the current GitHub main, not the
unavailable Antigravity-only commit a323692.

- Exact approved Ollama identifiers and explicit latest aliases only; model names
  are allowlisted, not cryptographic attestation of the underlying weights.
  No cloud inference, and no unapproved local inference or setup downloads.
  Existing disallowed config assignments migrate to the approved profile, with
  the old values retained in a diagnostic field. No locally installed weights
  are deleted or downloaded automatically.
- Runtime selection uses RAM and free memory, GPU budgets and real health
  telemetry. Values are conservative planning estimates; inference can still
  fail when memory consumption changes. No model should be invoked on an unknown
  or insufficient measured budget. The portable bundle is a plan, not a
  populated SSD. No hardware speed or longevity improvement is claimed.
- On macOS/Linux, a pre-existing installation using the former ~/Jarvis data
  path is not deleted. Stop all Jarvis processes and copy the complete data
  directory to the new canonical config folder before starting the updated app.
  Back up the old directory first. Windows APPDATA and portable_data are unchanged.
- Finance data is local, paper-only and disabled unless enabled; tax reserves
  and trading results are hypothetical, not professional financial advice.
- Watchdog installers are per user. Run only one watchdog; the supervisor
  manages only its own child. Resume offers restore context, never execute
  pending actions. Live Windows Task Scheduler, macOS launchd, Linux systemd,
  portable SSD mounts, GPU sensors and Ollama unload behavior still require
  platform-specific smoke testing. Windows forced termination is not equivalent
  to a graceful shutdown.
- PC Health uses actual measured sensors with unavailable readings reported as
  unavailable. Retention maintenance affects only Jarvis-named backups and
  the local audit rotation. Preserve backups before upgrading.

Do not merge until the mandatory workflow and existing repository tests are green.

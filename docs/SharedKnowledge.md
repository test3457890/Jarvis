# Local reference and shared knowledge (development candidate)

Jarvis can explicitly import a small owner-approved reference snapshot from an existing local Git checkout. There is no automatic fetch, background synchronization, cloud model call, training, or private repository dependency. Optional global revision-notice publishing to an existing local sync folder is described in [Local routing, notice synchronization and wellbeing](ReferenceRouting.md); the separate desktop sync client handles transport. This consumes an independently supplied full commit and checks the local origin, exact regular-file Git objects and manifest routes; the owner must establish the source and revision independently. SHA-256 checks detect changes, not publisher authenticity. A local OS user with access to the data directory can alter stored state; this is not a separate sandbox or encrypted vault.

## Set up a local policy snapshot

Obtain an authorized checkout of the reference repository outside Jarvis. Verify the owner-approved commit independently. Do not paste credentials into commands or use token-bearing remote URLs. Replace the example placeholders, choose a UTC expiry within one year, and run:

```text
python -m jarvis reference preview --checkout /path/to/reference --repository OWNER/REPO --revision FULL_40_CHARACTER_SHA --expires 2027-01-28T00:00:00Z --route writing
python -m jarvis reference activate --checkout /path/to/reference --repository OWNER/REPO --revision FULL_40_CHARACTER_SHA --expires 2027-01-28T00:00:00Z --route writing --approve PREVIEW_DIGEST
python -m jarvis reference status
```

Use the exact same arguments for activation and the digest from the preview. Preview shows the locally stored file diff, which may be private. Do not distribute it. Global snapshots allow only writing and accessibility routes; for organization- or project-specific routes, select a matching Jarvis project name with `--scope PROJECT`, and repeat the workflow. Only global and the active project's exact snapshot are read; mismatched revisions, expired snapshots, corrupt state, or excessive required context block model inference rather than silently dropping mandatory policy. The active snapshot is a user preference below built-in security and authorization. For rollback, review `reference status --scope PROJECT` and explicitly pass the previous digest to `reference rollback --scope PROJECT --approve PREVIOUS_DIGEST`. Expired snapshots cannot be reactivated.

The snapshot internally uses the proposed local reference pack shape and stores content in local app data. The CLI builds from a trusted local Git checkout rather than accepting a self-asserted arbitrary exported pack. No automatic route guessing or remote lookup is performed.

## Local evidence

```text
python -m jarvis knowledge index --scope PROJECT --collection technical_docs /path/to/approved/documents
python -m jarvis knowledge search --scope PROJECT --collection technical_docs "specific question"
python -m jarvis knowledge status --scope PROJECT
```

One selected root per scope and collection. Reindex explicitly when documents change; a missing root is not a deletion. Existing legacy index tables are kept intact but are not searched automatically since their organization scope is unknown. Reindex verified source folders into the proper scopes to use the new index. The CLI and search skill use lexical FTS5 by default; the library can optionally rerank lexical candidates with a caller-supplied approved local embedding callback. This is not full semantic-only retrieval. Search returns at most four chunks in the assistant skill with source path, hash and index timestamp. It does not prove the underlying source is still current. Retrieval is not authority and cannot authorize actions.

## Reviewable exchange

Prepare a small text file containing only approved task context. External sharing is manual and independent of Jarvis:

```text
python -m jarvis reference packet task.txt --destination "approved assistant" --scope PROJECT
python -m jarvis reference packet task.txt --destination "approved assistant" --scope PROJECT --approve PREVIEW_DIGEST
python -m jarvis reference candidate proposal.txt --scope PROJECT
python -m jarvis reference candidate proposal.txt --scope PROJECT --approve PREVIEW_DIGEST
```

Packet output is for local review and manual transfer only. It does not attach memory, retrieved documents, reference contents, or send anything. Redaction is best-effort, not proof that text lacks restricted information. Review it carefully and comply with organizational policy. Candidate staging stores a redacted untrusted proposal in the local candidate inbox; it does not change active policy, train a model, or ingest the proposal into knowledge or memory. Verify the underlying source and separately approve any appropriate local document indexing or reference repository review.

## Collective memory

See [Collective AI memory](CollectiveMemory.md) for reviewed, scoped evidence from multiple AI assistants, deduplication and revocation. This is not automatic access to provider memory, an approved policy import or model training.

## Limits

This first integration exposes explicit CLI actions and a scoped local search skill, not a new HUD or public MCP/HTTP service. Voice dictation clarification is advisory prompt behavior; risky generic confirmations require an exact, unambiguous affirmative and mixed affirmative replies cancel. Physical-model quality, hardware latency, cross-platform storage behavior and long-term indexing performance need real device tests. Existing mandatory architecture rules remain in force. Do not make the local reference private data public, connect it to a remote service, or add runtime fetching to resolve access problems.

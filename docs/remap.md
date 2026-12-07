# Remap session stores after a checkout move

Type: operations guide; document types 1. Move checkouts using the Ops checkout-move runbook, then use
`hq remap` on each host to update its local session stores. Use one mapping
per host for all moved checkouts, aliases and worktree storage paths in the
same window. Review the dry run before closing harness sessions for the apply.

## Mapping

Keep the mapping and its backups in private persistent storage. Add one
`[[entry]]` for each old spelling and the corresponding new path.

```toml
backup_dir = "/private/persistent/remap-backups"

[[entry]]
old = "/checkouts/alpha"
new = "/checkouts/group/alpha"

[[entry]]
old = "/checkouts/beta"
new = "/checkouts/group/beta"
```

The match is an exact directory or a path below it. Keep source and
destination trees disjoint so a retry leaves already mapped paths in place.
A plain entry applies to
every supported writer. For a path reused by multiple projects, set
`repository_url` to match Codex's `session_meta.git.repository_url`, or
`before = "2026-08-04"` to match Claude history entries older than that UTC day.
Set `claude_json = "archive"` on a plain entry to keep the old Claude
project settings in the backup instead of renaming their key.

Malformed JSONL mentioning an old path stops the relevant check. A known torn
line can be retained unchanged with a `[[tolerate]]` table containing its
`path`, 1-based `line`, and SHA-256 digest prefix `sha256`. The declaration
must still identify that same malformed line on each run.

## Dry run, apply and verify

```sh
hq remap mapping.toml
hq remap mapping.toml --apply
hq remap mapping.toml --verify
```

The dry run reports matched and residual records per home without rewriting
transcripts or database rows. A SQLite read can create WAL or shared-memory
sidecars. `--home DIR` selects a different user home layout for a rehearsal.
For apply and restore, use a plain terminal with all harness sessions exited
and store writers stopped. The command checks for harness processes and
preflights all selected stores before the first write. A completed apply
prints one backup directory for the batch. A second apply should change zero
records. Keep the mapping and all backups produced by the window.

The home declaration covers personal and work Claude Code and Codex, plus Pi
and Antigravity. The command also checks the original per-user OpenCode
database.

- Claude Code moves project directories and updates history, project settings
  and transcript cwd fields, including `wireIngestContext.<tool>.cwd`. A
  directory with no remaining path evidence is reported as unexplained.
  Resolve any such directory before declaring the checkout move verified.
- Codex updates live and archived rollout paths in path fields and cwd in the
  threads index. Trust settings and launcher configuration follow their owners'
  move procedures.
- Pi moves matching version-3 session files into the picker directory for the
  new cwd and updates the header. Conversation records keep their original bytes.
- Antigravity reports matching local workspace URIs from the conversation summary
  database. A match blocks apply and verify. Its native conversation state needs
  its own relocation procedure alongside the database before this mapping can run.
- OpenCode updates project and session directories in the per-user database.

After a successful remap, refresh Obs through its normal `obs index --json`
route in the approved move window. The derived index reparses changed sources
and can supersede a missing transcript path when a present file covers the
same session. Check the index summary and saved direct references after the
move. Keep the session archive's original paths, manifests and digests as
recovery evidence. Subsequent archive captures observe rewritten live files
through normal versioning.

## Restore

```sh
hq remap mapping.toml --restore /path/to/completed/batch-backup
```

Restore checks every affected home for changed files, databases and occupied
original paths before reversing the first home. Use the same mapping and
home that applied it. A flat backup from Ops can also be restored with its
original mapping and home. For a flat backup made with a relative home, run
from the original working directory. If apply is interrupted, keep its partial backup
and rerun the same mapping after resolving the cause. If verification or
automatic restore refuses, use the saved journals, manifests and database
copies to recover the affected stores before reopening the harnesses.

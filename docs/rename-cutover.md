# Project rename cutover

Type: guide; document types 1. Operate the currently unversioned reusable
rename-cutover command and its snapshot/receipt boundaries. See [home links](home-links.md)
for link ownership and the tasks project's lifecycle guide for rename authority.

## Scope and preparation

The tool supports in-tree and detached records layouts; linked overlays are
refused. A rename is a live multi-project/host operation, not a documentation
maintenance command. A reviewed project-specific packet supplies old/new prefixes,
paths, repositories to retarget and actual frozen revisions. Names below are
placeholders, never defaults inferred from the current machine.

Read `tools/rename-cutover --help` and the selected subcommand help for arguments.
Save all needed snapshots on task-owned persistent storage. Confirm source and
records ownership/cleanliness, host resource state and an approved recovery window
before apply. A missing tasks checkout/registry or ambiguous records layout stops
rather than falling back to code-root records.

## Current blockers

Do not start a live cutover until both are fixed. Observed 2026-12-22 in disposable
sandboxes, with one in-tree and one detached project:

- `tasks rename` writes `format: "3"` into the renamed records, which tasks then refuses
  (tasks-66e63b). An in-tree cutover stops at `retarget` and again at `verify`; a detached
  one stops inside `apply`, when the rename commit is refused.
- `rollback` refuses once `apply` has completed, with `guard: … changed outside <old>/<new>:
  timing/record-writes.jsonl`. tasks appends to that log on every record write, and the
  guard reads it as someone else's change (hq-e4fb7a). The same refusal can stop a rollback after
  `apply` stopped partway.

With the first blocker worked around in the sandbox, `save` through `retarget --forward` ran
in the order below for both layouts, but `--forward` had nothing to retarget, so its write
outside the snapshot was not exercised. Neither was the other host's adoption.

## Run the cutover

1. `save`, from the checkout being renamed, with `--snapshot` on task-owned persistent
   storage and one `--repo` for each repository to retarget. It copies the tool into the
   snapshot. Run every later command as `<snapshot>/rename-cutover <command> --snapshot
   <snapshot>`, because `apply` moves the checkout.
2. `apply`. It commits the rename through the tasks receipt, moves the checkout, and commits
   a detached project's new checkout path. There is no commit for you to make here.
3. `retarget --repo <repository>`, once for each `--repo` given to `save`. A detached
   project's record edits are committed for you. In an in-tree repository they are left
   uncommitted: review and commit them yourself.
4. `link`, then `verify`. `verify` refuses uncommitted changes under the prefixes it owns in
   a records repository; commit those there and run it again. Go on only once `verify`
   passes: rollback ends with the next step.
5. On each other host, wait until sync has delivered the moved checkout and the committed
   records, then run `tasks rename OLD NEW --adopt` in the new root. No `init` follows.
6. `retarget --forward`, only after every other host has adopted. It prints each project it
   changed. Commit an in-tree project's record edits yourself, and check that a detached
   project's were committed (`git status` in the records repository): the command does not
   report a commit that was deferred or failed, and no later step checks.

`rollback` is the way back from steps 2 to 4. It stops at the first check that fails and
leaves the state for a person. Do not run it once any other host has adopted: it would
restore the old names here while that host keeps the new ones. The tool cannot see the
adoption and refuses only after `retarget --forward` first writes, so a failure from step 5
on goes to a person. With no other host, rollback ends at that first write. Never retry a
failed step blindly: read [failure diagnosis](#failure-diagnosis) first.

## Command contracts

| Command | Contract |
| --- | --- |
| save | Snapshot original code/records state, live unfiltered configuration, private selections and required ownership metadata; refuse existing conflicting rename receipt |
| apply | Run tasks rename, commit through its receipt before moving the checkout, then move/repoint storage and commit detached config relocation |
| retarget --repo | Repair references in a named snapshot participant; refuse deferred record commits |
| link | Apply declared home links from the renamed main checkout |
| verify | Check names, owner paths, links and absence of an unfinished rename receipt |
| retarget --forward | Update projects outside the rollback set, after the other hosts adopt; the tool refuses rollback after its first write |
| rollback | Restore only the recorded owned state, stopping at the first failed guard |

Tasks owns alias registration, receipt validation/consumption and record-commit
locking. Hq calls that interface; it never unlinks a rename receipt or duplicates
its internal digest rules. A receipt commit failure stops before moving. A detached
config commit failure stops after moving/repointing, preserving the recoverable
state and printing the actual failed boundary. Successful command warnings remain
visible; malformed JSON/warnings output is a failure to establish completion.

Do not substitute an init call for adoption on another host. Host-local storage links need their own
registered route and actual target; inspect the packet instead of assuming every
host has the same physical path.

## Snapshot and rollback boundaries

Snapshot meta.json identifies the source checkout, participant repositories,
original heads/branches and storage/record paths. Live file patches are kept
unfiltered: committed filtered blobs do not contain the user's picks/trust.
Other projects' records in a shared records repository are never a whole-repo
reset target. Rollback restores only the owned old/new prefix and participant
record paths, leaving independent projects' work untouched.

Untracked/ignored owned-prefix input, staged records elsewhere and changed/new
foreign inventories have distinct guards. An unchanged original inventory is
original state, not proof of an intervening write. A changed inventory must still
name the expected source/target/root. Preserve user edits rather than making a
snapshot appear valid by dropping them.

Rollback reverses the tasks rename and restores original code/config through the
saved ownership map. It can recreate empty owned directories and restore captured
records without touching detached participant code checkouts unnecessarily.
A guard failure leaves a partial state for inspection; do not report completion
or run an automatic new apply. After another host adopts or forward retargeting
writes, use a fresh reviewed recovery decision rather than claiming the original bounded rollback still applies.

## Failure diagnosis

A remaining rename-commit receipt means the operation did not finish its commit
boundary. A later bare tasks commit can validate a stale receipt against moved
paths and refuse; do not blindly retry after relocation. Inspect the stopped
apply boundary and use the snapshot's supported rollback before a fresh apply.

Deferred/failed record commits, dirty owned input, changed foreign state or
unreachable participant checkouts are not successful retargeting. Check actual
heads and committed records after failures: a commit may have succeeded before a
later report/cleanup error. Keep source snapshots and branch refs until their
owner has verified both adoption and evidence disposition. No command in this
guide authorizes Git history rewriting, remote publication or backup deletion.

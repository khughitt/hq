# Plan usage

Type: guide; document types 1. `hq usage` shows how much of a plan window each harness
account has used and when that window resets. Its colours come from the
[palette](palette.md), and its reset times use the
age ramp of the [session picker](sessions.md).

```sh
tools/hq usage --pretty                       # personal homes, weekly windows
tools/hq usage --pretty --time-window 5h      # the 5-hour windows instead
tools/hq usage --pretty --home work           # or --home all
tools/hq usage --harness agy                  # JSON, the default
```

The [output settings](sessions.md#output-formats) choose the format and colour. In the
`--pretty` report each line is one window of one account: the home (on its first line), a scope when the
window covers only some models (`Fable`, `Claude / GPT`, `Gemini`; blank for the
account-wide window), percent used, and the reset in local time with the time
remaining. An account with no window of the chosen span says so. The footer names the
span and the homes in the selection that have no login file. JSON reports the same
selection, windows included only for the chosen span.

The reset time is coloured by how much of the window is still ahead: a reset a whole
window away (seven days in the `1w` view, five hours in the `5h` view) is the vivid end
of the ramp `hq sessions` uses for age, and it fades to gray as the reset approaches.
Account names use their harness identity from the HQ palette. Usage at 70 percent
uses caution and usage at 90 percent uses alert. Human rows reflow to labelled
account blocks when the available width is too narrow for the table.

## Sources

| Harness | Homes | Login read | Endpoints |
| --- | --- | --- | --- |
| Claude Code | claude, claude-work | `.credentials.json` `claudeAiOauth` | `GET api.anthropic.com/api/oauth/usage` |
| Codex | codex, codex-work | `auth.json` `tokens` | `GET chatgpt.com/backend-api/wham/usage` |
| agy (Antigravity) | agy | `antigravity-oauth-token` | `GET aicode.googleapis.com/v1alpha/remote:getUserQuotaSummary` |

These are the internal endpoints each harness uses for its own usage display; none is
a documented API. A response whose shape changed is reported as an error on that
account rather than read as empty. The agy endpoints answer 403 to a User-Agent they do
not recognise, so that request sends `antigravity`. pi and opencode have no plan quota
to read.

Claude Code's `weekly` limit group is the `1w` window and its `session` group the `5h`
one. Codex windows are matched by their length in seconds.

agy's summary has a weekly and a 5-hour bucket for each model group, the same figures
agy's own `/usage` shows; the groups appear as `Gemini` and `Claude / GPT`. (cloudcode-pa's
`retrieveUserQuotaSummary`, which agy also calls, returned only the Claude / GPT group
when probed on 2026-11-26.) If an agy bucket omits its reset time, the row still
shows the usage percentage and JSON reports `"resets_at": null`.

A window whose span a source does not state is shown in every view, marked
`(window ?)`.

## Tokens

`hq usage` reads each home's access token and never refreshes it: a refresh rotates
tokens that a running harness owns and could sign it out. A token past its expiry is
reported on its account (`token expired …; use <harness> in this home to refresh it`)
with no request sent. Claude Code and agy tokens are short-lived and are refreshed by
using that harness; agy's lasts about an hour.

The command exits 1 when any shown account reports an error, so a script can tell a
full report from a partial one.

# Fixture qualification records

The two files that qualify the fixture composition's Claude Code SessionStart and Stop relay
lines, laid out as an operator keeps them (`docs/hook-routes.md`, Qualification and host checks).

- `claude-code.json` is the schema-2 HookQualification record copied from relay. Its contract
  blocks hold Claude Code 2.1.331 in the `interactive` and `print` session modes.
- `claude-code.build.json` is the operator's own. Its one build entry holds the donor-2
  composition's results at relay v0.5.0's commit.

Both were frozen from a real operator's records and neutralized: owners and evidence text are
generic, and the build entry's `configDigest` is the digest of the `donor-2-shared` subscriber
file as expanded for the home `/home/fixture`. Tests that qualify against another home rewrite
`configDigest` for it (see `qualified_checkout` in `tools/test_hook_routes_render.py`).

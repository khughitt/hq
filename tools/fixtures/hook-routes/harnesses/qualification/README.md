# Fixture qualification records

`claude-code.json` is the schema-2 HookQualification record for the fixture composition's
Claude Code SessionStart and Stop relay lines. Its build entry holds the donor-2 composition's
results at relay v0.5.0's commit; its contract blocks hold Claude Code 2.1.331 in the
`interactive` and `print` session modes. It was frozen from a real operator's records and
neutralized: owners and evidence text are generic, and the build entry's `configDigest` is
the digest of the `donor-2-shared` subscriber file as expanded for the home `/home/fixture`.
Tests that qualify against another home rewrite `configDigest` for it (see
`qualified_checkout` in `tools/test_hook_routes_render.py`).

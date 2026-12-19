tt := "tools/tt"
ci_remote := "origin"
ci_suite_refs := "refs/heads/*"

# Once per clone, and again after pulling a change to the recipe: hq's git hooks, then the
# operator directory local/ (its own repository), seeded from examples/ without overwriting.
setup:
    git config core.hooksPath .githooks
    tools/setup-local "{{justfile_directory()}}"

# Regenerate the identity regions of README.md and AGENTS.md from identity.toml.
docs:
    python3 tools/ops-docs write

# Report the home links links.toml wants on this host; `just link --apply` converges them.
link *args:
    tools/harness-links {{args}}

# Exit non-zero when this host's home links drift from links.toml.
link-check:
    tools/harness-links --check

# Check this host's live operator state in local/: render record, links, hooks, host, local/tests.
check-local:
    tools/check-local

# Write lore's long-wait rule (rule:369c0028) into the operator's Codex configs in local/.
# Every change goes live at once and needs the user's approval first.
codex-instructions:
    #!/usr/bin/env bash
    set -euo pipefail
    configs=(local/harnesses/codex/config.toml)
    if [ -f local/harnesses/codex/work/config.toml ]; then configs+=(local/harnesses/codex/work/config.toml); fi
    tools/codex-instructions write "${configs[@]}"

# Policy decides before the local worker budget is requested.
test:
    {{tt}} test -- host-budget run -- just _test-suite --warn-stale-facts

# Hosted workers are explicit; only the workflow supplies TT_FORCE.
ci-test:
    {{tt}} ci-test -- just _test-suite

[private]
[positional-arguments]
_test-suite *args:
    tools/test-suite "$@"

test-full:
    TT_FORCE=1 just test

# Focused tests retain argument boundaries and the host's worker budget.
[positional-arguments]
test-one +args:
    {{tt}} test-one -- host-budget run -- uv run -q --no-python-downloads --python "${HQ_TEST_PYTHON:-/usr/bin/python3}" --with pytest==9.2.0 --with pytest-xdist==3.8.0 pytest -p no:httpbin "$@"

check-hygiene:
    {{tt}} check-hygiene -- .githooks/pre-commit

ci-hygiene:
    {{tt}} hook-ci-hygiene -- .githooks/pre-commit --ci

hook-pre-push: check-hygiene test

hook-pre-push-fast: check-hygiene test

# Install the pinned pi (harnesses/pi/package.json and its lock) under ~/.local/share/pi/<version>,
# outside the synced checkout; harnesses/pi/bin/pi runs it. pi needs no lifecycle scripts (its README).
# Rerun the pi probes after a version change.
pi-install:
    #!/usr/bin/env bash
    set -euo pipefail
    version=$(node -p "require('./harnesses/pi/package.json').dependencies['@earendil-works/pi-coding-agent']")
    dest="${PI_INSTALL_ROOT:-$HOME/.local/share/pi}/$version"
    mkdir -p "$dest"
    cp harnesses/pi/package.json harnesses/pi/package-lock.json "$dest/"
    npm ci --prefix "$dest" --ignore-scripts --no-fund --no-audit

# Install the pinned relay outside the synced checkout; relay/bin/relay runs it. The system
# npm installs it, as the system node runs it: a version manager's npm on PATH may predate
# npm's fix for --allow-git=root under npm ci (npm 11.9 refuses the direct Git dependency).
relay-install:
    #!/usr/bin/env bash
    set -euo pipefail
    version=$(/usr/bin/node -p "require('./relay/package.json').dependencies.relay.split('#')[1]")
    dest="${RELAY_INSTALL_ROOT:-$HOME/.local/share/relay}/$version"
    mkdir -p "$dest"
    cp relay/package.json relay/package-lock.json "$dest/"
    "${RELAY_NPM:-/usr/bin/npm}" ci --prefix "$dest" --ignore-scripts --allow-git=root --no-fund --no-audit

# Install the route table's live subscriber files without overwriting different bytes.
relay-subscribers:
    tools/hook-routes deploy live

# Reconcile against the base selected by the same table as the live hook files.
relay-reap:
    #!/usr/bin/env bash
    set -euo pipefail
    base="$(tools/hook-routes reconcile-base)"
    relay/bin/relay reap --subscribers "$base/relay/subscribers.json"

# Validate and test each Claude Code mod under harnesses/claude/mods (needs the claude CLI).
mods:
    for mod in harnesses/claude/mods/*/; do claude plugin validate "$mod" && claude plugin test "$mod" || exit 1; done

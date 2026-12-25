"""`hq usage` over a fake transport: each provider's response shape, expired tokens, and
the command's rows, JSON and exit status. No network; credentials are fake files."""
import argparse
import base64
import json
import re
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hq_cli import usage
from hq_cli.cli import parser

NOW = datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc)
FAR_S = int(datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp())   # run() reads the real clock
PAST_S = int(NOW.timestamp()) - 3600

CLAUDE = {
    "five_hour": None,
    "seven_day": {"utilization": 73.0, "resets_at": "2026-11-28T13:59:59.926835+00:00"},
    "extra_usage": {"is_enabled": False},
    "limits": [
        {"kind": "weekly_all", "group": "weekly", "percent": 73, "resets_at": "2026-11-28T13:59:59.926835+00:00",
         "scope": None},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 38, "resets_at": "2026-11-28T13:59:59.927012+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}},
    ],
}
CODEX = {
    "plan_type": "team",
    "rate_limit": {
        "primary_window": {"used_percent": 100, "limit_window_seconds": 18000, "reset_at": 1795726150},
        "secondary_window": {"used_percent": 42, "limit_window_seconds": 604800, "reset_at": 1796241165},
    },
    "credits": {"has_credits": True, "unlimited": False, "balance": None},
    "additional_rate_limits": None,
}
AGY = {"summary": {"response": {"groups": [
    {"displayName": "Gemini Models", "buckets": [
        {"bucketId": "gemini-weekly", "window": "weekly", "resetTime": "2026-12-03T09:53:29Z",
         "remainingFraction": 0.65701103},
        {"bucketId": "gemini-5h", "window": "5h", "resetTime": "2026-11-27T00:53:29Z", "remainingFraction": 0.9799967},
    ]},
    {"displayName": "Claude and GPT models", "buckets": [
        {"bucketId": "3p-weekly", "window": "weekly", "resetTime": "2026-12-03T13:18:52Z", "remainingFraction": 0.4392603},
        {"bucketId": "3p-5h", "window": "5h", "resetTime": "2026-11-26T23:20:45Z", "remainingFraction": 0.8785206},
    ]},
]}}}


def jwt(exp: int) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"e30.{claims}.sig"


def write_homes(root: Path, *, claude_expires_ms=FAR_S * 1000, codex_exp=FAR_S,
                agy_expiry="2029-12-31T19:00:00.854108362-05:00") -> Path:
    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-claude", "expiresAt": claude_expires_ms, "subscriptionType": "max"}}))
    (root / ".codex-work").mkdir()
    (root / ".codex-work" / "auth.json").write_text(json.dumps({"tokens": {
        "access_token": jwt(codex_exp), "account_id": "acct-fake"}}))
    (root / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (root / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text(json.dumps({"token": {
        "access_token": "fake-agy", "expiry": agy_expiry}}))
    return root


class Fake:
    def __init__(self, responses: dict[str, dict]):
        self.responses, self.calls = responses, []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        if url not in self.responses:
            raise usage.UsageReadError(f"HTTP 404 from {url}")
        return self.responses[url]


def fake_all() -> Fake:
    return Fake({usage.CLAUDE_URL: CLAUDE, usage.CODEX_URL: CODEX, usage.AGY_URL: AGY})


def account(root: Path, name: str, transport, now=NOW) -> usage.Account:
    home = next(h for h in usage.homes(root) if h.name == name)
    return usage.read_account(home, transport, now)


def args(*argv: str) -> argparse.Namespace:
    """The pretty report's arguments, unless the test asks for JSON."""
    return parser().parse_args(["usage", *([] if "--json" in argv else ["--pretty"]), "--color", "never", *argv])


def test_claude_reads_weekly_and_scoped_limits(tmp_path):
    fake = fake_all()
    result = account(write_homes(tmp_path), "claude", fake)
    assert result.error is None and result.plan == "max"
    assert [(w.scope, w.span, w.used_percent) for w in result.windows] == [("", "1w", 73.0), ("Fable", "1w", 38.0)]
    assert fake.calls[0][1]["Authorization"] == "Bearer fake-claude"


def test_codex_reads_both_windows_and_a_balance_free_credit(tmp_path):
    result = account(write_homes(tmp_path), "codex-work", fake_all())
    assert result.plan == "team"
    assert [(w.scope, w.span, w.used_percent) for w in result.windows] == [("", "5h", 100.0), ("", "1w", 42.0)]
    assert result.notes == ()


def test_agy_reads_weekly_and_5h_for_the_gemini_and_claude_gpt_groups(tmp_path):
    fake = fake_all()
    result = account(write_homes(tmp_path), "agy", fake)
    assert [(w.scope, w.span, w.used_percent) for w in result.windows] == [
        ("Gemini", "1w", 34.3), ("Gemini", "5h", 2.0), ("Claude / GPT", "1w", 56.1), ("Claude / GPT", "5h", 12.1)]
    assert fake.calls == [(usage.AGY_URL, fake.calls[0][1], None)]
    assert fake.calls[0][1]["User-Agent"] == "antigravity"


def test_agy_keeps_weekly_and_5h_usage_when_a_reset_time_is_missing(tmp_path, capsys):
    payload = deepcopy(AGY)
    bucket = payload["summary"]["response"]["groups"][1]["buckets"][1]
    del bucket["resetTime"]
    bucket["remainingFraction"] = 1
    fake = Fake({usage.AGY_URL: payload})
    root = write_homes(tmp_path)

    assert usage.run(args("--harness", "agy"), root, {}, fake) == 0
    out = capsys.readouterr().out
    assert re.search(r"^agy +Gemini +34% used", out, re.M)
    assert re.search(r"^ +Claude / GPT +56% used", out, re.M)

    assert usage.run(args("--harness", "agy", "--time-window", "5h", "--json"), root, {}, fake) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["accounts"][0]["windows"][1] == {
        "scope": "Claude / GPT", "span": "5h", "used_percent": 0.0, "resets_at": None}


@pytest.mark.parametrize("name, overrides", [
    ("claude", {"claude_expires_ms": PAST_S * 1000}),
    ("codex-work", {"codex_exp": PAST_S}),
    ("agy", {"agy_expiry": "2026-11-26T12:00:00.123456789-05:00"}),
])
def test_an_expired_token_is_reported_without_a_request(tmp_path, name, overrides):
    fake = fake_all()
    result = account(write_homes(tmp_path, **overrides), name, fake)
    assert result.error.startswith("token expired") and fake.calls == []


def test_a_changed_response_shape_is_an_error_not_an_empty_account(tmp_path):
    fake = fake_all()
    fake.responses[usage.CLAUDE_URL] = {"seven_day": {}}
    result = account(write_homes(tmp_path), "claude", fake)
    assert "shape changed" in result.error and result.windows == ()


def test_an_api_key_codex_home_has_no_plan_quota(tmp_path):
    root = write_homes(tmp_path)
    (root / ".codex-work" / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "sk-fake", "tokens": None}))
    assert "no ChatGPT login" in account(root, "codex-work", fake_all()).error


def test_run_defaults_to_personal_homes_and_the_week(tmp_path, capsys):
    assert usage.run(args(), write_homes(tmp_path), {}, fake_all()) == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.match(r"claude +73% used \(caution\) +Sat 28 Nov \d\d:\d\d \(in ", lines[0])   # countdown follows the real clock
    assert [line.split()[0] for line in lines if not line.startswith(" ")] == ["claude", "agy", "1w"]
    assert re.match(r"^agy +Gemini +34% used", next(line for line in lines if line.startswith("agy")))
    assert lines[-1].endswith("no login: codex")


def test_run_5h_view_keeps_only_5h_windows_and_names_accounts_without_one(tmp_path, capsys):
    assert usage.run(args("--time-window", "5h", "--home", "all"), write_homes(tmp_path), {}, fake_all()) == 0
    out = capsys.readouterr().out
    assert re.search(r"^claude +no 5h window reported$", out, re.M)
    assert re.search(r"^codex-work +100% used", out, re.M)
    assert re.search(r"^agy +Gemini +2% used", out, re.M)
    assert re.search(r"^ +Claude / GPT +12% used", out, re.M)
    assert "42%" not in out


def test_run_exits_1_and_shows_the_error_when_an_account_fails(tmp_path, capsys):
    fake = fake_all()
    del fake.responses[usage.CODEX_URL]
    assert usage.run(args("--home", "work"), write_homes(tmp_path), {}, fake) == 1
    assert re.search(r"^codex-work +error: HTTP 404 from https://chatgpt.com/", capsys.readouterr().out, re.M)


def test_an_unestablished_window_shows_in_every_view_marked(tmp_path, capsys):
    fake = fake_all()
    fake.responses[usage.AGY_URL] = {"summary": {"response": {"groups": [{"displayName": "Gemini Models", "buckets": [
        {"window": "daily", "resetTime": "2026-11-27T00:00:00Z", "remainingFraction": 0.5}]}]}}}
    for span in ("1w", "5h"):
        usage.run(args("--harness", "agy", "--time-window", span), write_homes(tmp_path / span), {}, fake)
        assert re.search(r"^agy +Gemini daily \(window \?\) +50% used", capsys.readouterr().out, re.M)


def test_reset_colour_runs_from_vivid_at_a_full_window_to_gray_at_zero():
    from hq_cli import color
    assert color.reset_colour(1.0) == color.ramp_colour(0.0)
    assert color.reset_colour(0.0) == color.ramp_colour(1.0)
    assert color.reset_colour(1.5) == color.reset_colour(1.0) and color.reset_colour(-0.2) == color.reset_colour(0.0)


def test_run_json_follows_the_view(tmp_path, capsys):
    assert usage.run(args("--json", "--harness", "codex", "--home", "work"), write_homes(tmp_path), {}, fake_all()) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["time_window"] == "1w" and [a["home"] for a in report["accounts"]] == ["codex-work"]
    assert report["accounts"][0]["windows"] == [
        {"scope": "", "span": "1w", "used_percent": 42.0, "resets_at": "2026-12-02T19:52:45+00:00"}]
    assert report["absent"] == []


def test_usage_paints_quota_severity_and_harness_identity_independently():
    from hq_cli import color

    account = usage.Account("codex-personal", "codex", "personal", windows=tuple(
        usage.Window(subject, "1w", used, None)
        for subject, used in (("low", 42), ("high", 73), ("critical", 95))))
    plain = "\n".join(usage.format_accounts([account], "1w", color.Painter(None), NOW))
    painted = "\n".join(usage.format_accounts([account], "1w", color.Painter("truecolor"), NOW))
    assert "\x1b[38;2;75;153;215mcodex-personal" in painted
    assert "\x1b[38;2;182;139;22m73% used" in painted
    assert "\x1b[1;38;2;219;66;65m95% used" in painted
    assert "42% used" in painted and "42% used\x1b" not in painted
    assert re.sub(r"\x1b\[[0-9;]*m", "", painted) == plain


def test_narrow_quota_report_keeps_scope_and_percentage_with_the_home():
    from hq_cli import color

    account = usage.Account("codex-personal", "codex", "personal",
                            windows=(usage.Window("long scoped quota name", "1w", 73, None),))
    lines = usage.format_accounts([account], "1w", color.Painter(None), NOW, width=30)
    assert lines[0] == "codex-personal"
    assert "long scoped quota name" in " ".join(lines)
    assert "73% used (caution)" in " ".join(lines)
    assert all(len(line) <= 30 for line in lines)


def test_quota_threshold_roles_stay_distinct_in_plain_text():
    from hq_cli import color

    account = usage.Account("claude", "claude", "personal", windows=tuple(
        usage.Window(str(used), "1w", used, None) for used in (69.6, 70, 89.6, 90)
    ))
    rows = usage.format_accounts([account], "1w", color.Painter(None), NOW)
    for row, expected in zip(rows, ("70% used", "70% used (caution)",
                                    "90% used (caution)", "90% used (alert)"), strict=True):
        assert row.endswith(expected), row


def test_usage_color_precedence(tmp_path, capsys, monkeypatch):
    homes = write_homes(tmp_path)
    cases = (
        ([], {}, (False, False)),
        ([], {"HQ_COLOR": "auto"}, (False, True)),
        ([], {"HQ_COLOR": "auto", "NO_COLOR": ""}, (False, True)),
        ([], {"HQ_COLOR": "auto", "NO_COLOR": "0"}, (False, False)),
        ([], {"HQ_COLOR": "always"}, (True, True)),
        ([], {"HQ_COLOR": "always", "NO_COLOR": "1"}, (False, False)),
        (["--color", "never"], {"HQ_COLOR": "always"}, (False, False)),
        (["--color", "always"], {"NO_COLOR": "0"}, (True, True)),
        (["--color", "never"], {}, (False, False)),
        (["--color", "auto"], {}, (False, True)),
        (["--color", "auto"], {"NO_COLOR": ""}, (False, True)),
        (["--color", "auto"], {"NO_COLOR": "0"}, (False, False)),
        (["--color", "auto"], {"NO_COLOR": "1"}, (False, False)),
    )
    for flags, env, expected in cases:
        for tty, painted in zip((False, True), expected, strict=True):
            monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
            assert usage.run(parser().parse_args(["usage", "--pretty", *flags]), homes, env, fake_all()) == 0
            assert ("\x1b[" in capsys.readouterr().out) is painted, (flags, env, tty)


def test_an_account_with_no_windows_still_gets_a_row(tmp_path, capsys):
    fake = fake_all()
    fake.responses[usage.CODEX_URL] = {**CODEX, "rate_limit": {"primary_window": None, "secondary_window": None}}
    assert usage.run(args("--harness", "codex", "--home", "work"), write_homes(tmp_path), {}, fake) == 0
    assert re.search(r"^codex-work +no 1w window reported$", capsys.readouterr().out, re.M)

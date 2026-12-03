"""`hq usage`: plan quota per harness account (how much of a window is used, and when it
resets), read live from the endpoint each harness uses for its own usage display.

Claude Code reads api.anthropic.com/api/oauth/usage, Codex chatgpt.com/backend-api/wham/usage,
and agy (Antigravity, the Google harness) aicode.googleapis.com's getUserQuotaSummary,
which carries its Gemini and Claude / GPT groups. All are internal
endpoints, so a changed response shape is an error on that account, never a guess.
Tokens are read from each home's credential file and never refreshed: a refresh rotates
tokens a running harness owns. An expired token is reported on its account.
"""
from __future__ import annotations

import base64
import json
import sys
import shutil
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from harness_evidence.homes import Home, homes

from . import color

__all__ = ["Account", "Window", "add_parser", "read_account", "run"]

TIMEOUT_S = 20
USER_AGENT = "hq-usage"
CLAUDE_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_URL = "https://chatgpt.com/backend-api/wham/usage"
AGY_URL = "https://aicode.googleapis.com/v1alpha/remote:getUserQuotaSummary"
CREDENTIALS = {"claude": ".credentials.json", "codex": "auth.json", "agy": "antigravity-oauth-token"}
SPAN_SECONDS = {"1w": 7 * 86_400, "5h": 5 * 3600}
# Claude limit groups and agy bucket windows, by span.
CLAUDE_GROUPS = {"weekly": "1w", "session": "5h"}
AGY_WINDOWS = {"weekly": "1w", "5h": "5h"}
AGY_GROUP_NAMES = {"Gemini Models": "Gemini", "Claude and GPT models": "Claude / GPT"}

# (url, headers, JSON body or None for GET) -> parsed JSON object; raises UsageReadError.
Transport = Callable[[str, dict[str, str], dict | None], dict]


class UsageReadError(Exception):
    """One account's usage could not be read; the others still are."""


@dataclass(frozen=True)
class Window:
    scope: str                      # "" for the account-wide window, else a model or group ("Fable")
    span: str | None                # "1w" or "5h"; None when the source does not establish it
    used_percent: float
    resets_at: datetime | None      # UTC


@dataclass(frozen=True)
class Account:
    home: str
    harness: str
    kind: str
    plan: str | None = None
    windows: tuple[Window, ...] = ()
    error: str | None = None
    notes: tuple[str, ...] = field(default=())


def http(url: str, headers: dict[str, str], body: dict | None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                     headers={"User-Agent": USER_AGENT, **headers,
                                              **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise UsageReadError(f"HTTP {error.code} from {url}") from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise UsageReadError(f"{url}: {getattr(error, 'reason', error)}") from None
    except json.JSONDecodeError:
        raise UsageReadError(f"{url}: response is not JSON") from None
    if not isinstance(payload, dict):
        raise UsageReadError(f"{url}: response is not a JSON object")
    return payload


def utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def rfc3339(text: str) -> datetime:
    """An RFC 3339 time; fractions beyond microseconds (Go writes nanoseconds) are cut."""
    head, dot, rest = text.partition(".")
    if dot:
        digits = len(rest) - len(rest.lstrip("0123456789"))
        rest = rest[:min(digits, 6)] + rest[digits:]
        text = head + "." + rest
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def expired(at: datetime, harness: str, now: datetime) -> None:
    if at <= now:
        raise UsageReadError(f"token expired {at.astimezone():%Y-%m-%d %H:%M}; "
                             f"use {harness} in this home to refresh it")


def jwt_expiry(token: str) -> datetime:
    try:
        claims = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        return utc(payload["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        raise UsageReadError("access token is not a JWT with an exp claim") from None


def require(mapping: dict, key: str, where: str):
    if not isinstance(mapping, dict) or key not in mapping:
        raise UsageReadError(f"response has no {where}{key}: the endpoint's shape changed")
    return mapping[key]


def duration(seconds: int) -> str:
    if seconds % 86_400 == 0:
        return f"{seconds // 86_400}d"
    return f"{seconds // 3600}h" if seconds % 3600 == 0 else f"{seconds // 60}m"


def claude(credentials: dict, transport: Transport, now: datetime) -> tuple[str | None, list[Window], list[str]]:
    oauth = require(credentials, "claudeAiOauth", "")
    expired(utc(require(oauth, "expiresAt", "claudeAiOauth.") / 1000), "claude", now)
    body = transport(CLAUDE_URL, {"Authorization": "Bearer " + oauth["accessToken"],
                                  "anthropic-beta": "oauth-2025-04-20"}, None)
    windows = []
    limits = require(body, "limits", "")
    groups = {entry.get("group") for entry in limits}
    five_hour = body.get("five_hour")
    if five_hour and groups <= {"weekly"}:   # the limits list carries no session window
        windows.append(Window("", "5h", float(five_hour["utilization"]), rfc3339(five_hour["resets_at"])))
    for entry in limits:
        span = CLAUDE_GROUPS.get(entry["group"])
        model = ((entry.get("scope") or {}).get("model") or {}).get("display_name")
        scope = str(model or ("" if span else entry["group"]))
        windows.append(Window(scope, span, float(entry["percent"]),
                              rfc3339(entry["resets_at"]) if entry.get("resets_at") else None))
    notes = []
    extra = body.get("extra_usage") or {}
    if extra.get("is_enabled"):
        notes.append(f"extra usage on: {extra.get('used_credits')} of {extra.get('monthly_limit')} used")
    return oauth.get("subscriptionType"), windows, notes


def codex(credentials: dict, transport: Transport, now: datetime) -> tuple[str | None, list[Window], list[str]]:
    tokens = require(credentials, "tokens", "")
    if not tokens:
        raise UsageReadError("no ChatGPT login in auth.json (an API-key home has no plan quota)")
    token = require(tokens, "access_token", "tokens.")
    expired(jwt_expiry(token), "codex", now)
    body = transport(CODEX_URL, {"Authorization": "Bearer " + token,
                                 "ChatGPT-Account-Id": require(tokens, "account_id", "tokens.")}, None)
    limit = require(body, "rate_limit", "")
    spans = {seconds: span for span, seconds in SPAN_SECONDS.items()}
    windows = []
    for window in (limit.get("primary_window"), limit.get("secondary_window")):
        if window:
            seconds = int(window["limit_window_seconds"])
            span = spans.get(seconds)
            windows.append(Window("" if span else duration(seconds), span, float(window["used_percent"]),
                                  utc(window["reset_at"])))
    notes = ["additional rate limits not shown"] if body.get("additional_rate_limits") else []
    return body.get("plan_type"), windows, notes


def agy(credentials: dict, transport: Transport, now: datetime) -> tuple[str | None, list[Window], list[str]]:
    token = require(credentials, "token", "")
    expired(rfc3339(require(token, "expiry", "token.")), "agy", now)
    # The endpoint answers 403 to a User-Agent it does not recognise as Antigravity's.
    headers = {"Authorization": "Bearer " + token["access_token"], "User-Agent": "antigravity"}
    summary = require(require(transport(AGY_URL, headers, None), "summary", ""), "response", "summary.")
    windows = []
    for group in require(summary, "groups", "summary.response."):
        scope = AGY_GROUP_NAMES.get(group["displayName"], group["displayName"])
        for bucket in require(group, "buckets", "groups[]."):
            span = AGY_WINDOWS.get(bucket["window"])
            reset_time = bucket.get("resetTime")
            windows.append(Window(scope if span else f"{scope} {bucket['window']}", span,
                                  round((1 - float(bucket["remainingFraction"])) * 100, 1),
                                  rfc3339(reset_time) if reset_time is not None else None))
    return None, windows, []


READERS = {"claude": claude, "codex": codex, "agy": agy}


def read_account(home: Home, transport: Transport, now: datetime) -> Account:
    path = home.path / CREDENTIALS[home.harness]
    try:
        credentials = json.loads(path.read_text())
        plan, windows, notes = READERS[home.harness](credentials, transport, now)
    except UsageReadError as error:
        return Account(home.name, home.harness, home.kind, error=str(error))
    except json.JSONDecodeError:
        return Account(home.name, home.harness, home.kind, error=f"{path.name} is not JSON")
    except (KeyError, TypeError, ValueError) as error:
        return Account(home.name, home.harness, home.kind,
                       error=f"unexpected response shape ({type(error).__name__}: {error})")
    return Account(home.name, home.harness, home.kind, plan, tuple(windows), notes=tuple(notes))


def in_view(account: Account, span: str) -> Account:
    """The account with only the windows of this span, plus those whose span is unknown."""
    kept = tuple(window for window in account.windows if window.span in (span, None))
    return Account(account.home, account.harness, account.kind, account.plan, kept, account.error, account.notes)


def relative(at: datetime, now: datetime) -> str:
    seconds = max(0, int((at - now).total_seconds()))
    days, hours, minutes = seconds // 86_400, seconds % 86_400 // 3600, seconds % 3600 // 60
    return f"{days}d {hours}h" if days else f"{hours}h {minutes:02d}m"


def format_accounts(accounts: list[Account], span: str, painter: color.Painter, now: datetime,
                    *, width: int = 100) -> list[str]:
    """One line per window: home (on its first line), scope, percent used, and the reset,
    coloured by how much of the window is still ahead (bright at a full window, dim near 0)."""
    rows: list[list[tuple[str, tuple[str, ...]]]] = []
    for account in accounts:
        identity = color.harness_colour(account.harness)
        tint = (color.BOLD,) if account.kind == "work" else ()
        if identity:
            tint += (painter.fg(identity),)
        head = (account.home, tint)
        if account.error:
            rows.append([head, ("", ()), ("error: " + account.error, painter.role("alert"))])
            continue
        if not account.windows:
            rows.append([head, ("", ()), (f"no {span} window reported", (color.DIM,))])
        for index, window in enumerate(account.windows):
            scope = window.scope if window.span else f"{window.scope or 'window'} (window ?)"
            if window.resets_at:
                ahead = (window.resets_at - now).total_seconds() / SPAN_SECONDS[span]
                resets = (f"{window.resets_at.astimezone():%a %d %b %H:%M} (in {relative(window.resets_at, now)})",
                          (painter.fg(color.reset_colour(ahead)),))
            else:
                resets = ("", ())
            used = window.used_percent
            role = "alert" if used >= 90 else "caution" if used >= 70 else None
            label = f"{used:.0f}% used" + (f" ({role})" if role else "")
            rows.append([head if index == 0 else ("", ()), (scope, ()),
                         (label, painter.role(role) if role else ()), resets])
        for note in account.notes:
            rows.append([("", ()), ("", ()), (note, (color.DIM,))])
    columns = max((len(cells) for cells in rows), default=0)
    widths = [max((color.display_width(cells[i][0]) for cells in rows if i < len(cells) - 1), default=0)
              for i in range(columns)]
    lines = []
    for cells in rows:
        parts = [painter.paint(text, *params) for text, params in cells]
        row = "  ".join(part + (" " * (widths[i] - color.display_width(part)) if i < len(parts) - 1 else "")
                        for i, part in enumerate(parts)).rstrip()
        if color.display_width(row) <= width:
            lines.append(row)
        else:
            if parts[0]:
                lines.append(parts[0])
            lines.extend(color.pack_fields(parts[1:], width, indent="  "))
    return lines


def add_parser(commands) -> None:
    usage = commands.add_parser(
        "usage", help="plan quota per harness account: percent used and when it resets",
        description="Plan quota for each Claude Code, Codex and agy home, read live from each provider "
                    "with the home's own login. Tokens are never refreshed; an expired one is reported "
                    "on its account. Windows whose span the source does not establish show in every view.")
    usage.add_argument("--time-window", choices=tuple(SPAN_SECONDS), default="1w",
                       help="which quota window to show (default 1w)")
    usage.add_argument("--harness", choices=tuple(READERS))
    usage.add_argument("--home", choices=("personal", "work", "all"), default="personal",
                       help="which homes to read (default personal)")
    usage.add_argument("--json", action="store_true")
    usage.add_argument("--color", choices=("auto", "always", "never"), default="auto")


def selected(args, user_home: Path) -> tuple[list[Home], list[str]]:
    chosen = [home for home in homes(user_home)
              if home.harness in READERS
              and (args.harness is None or home.harness == args.harness)
              and (args.home == "all" or home.kind == args.home)]
    present = [home for home in chosen if (home.path / CREDENTIALS[home.harness]).is_file()]
    return present, [home.name for home in chosen if home not in present]


def run(args, user_home: Path, environ: dict[str, str], transport: Transport = http) -> int:
    present, absent = selected(args, user_home)
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=max(1, len(present))) as pool:
        read = list(pool.map(lambda home: read_account(home, transport, now), present))
    accounts = [in_view(account, args.time_window) for account in read]
    if args.json:
        print(json.dumps({"as_of": now.isoformat(), "time_window": args.time_window,
                          "accounts": [asdict(a) for a in accounts], "absent": absent},
                         default=lambda value: value.isoformat(), indent=1))
    else:
        painter = color.painter(args.color, sys.stdout.isatty(), environ)
        width = shutil.get_terminal_size((100, 0)).columns
        for line in format_accounts(accounts, args.time_window, painter, now, width=width):
            print(line)
        footer = f"{args.time_window} windows as of {now.astimezone():%H:%M}"
        if absent:
            footer += " · no login: " + ", ".join(absent)
        print(painter.paint(footer, color.DIM))
    return 1 if any(account.error for account in accounts) else 0

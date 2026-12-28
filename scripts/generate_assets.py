#!/usr/bin/env python3
"""Generate dual-theme Hero and Live Telemetry SVGs for aaryanmax/aaryanmax.

Design choices:
  - Python stdlib only: keeps GitHub Actions fast and avoids supply-chain/pip churn.
  - Separate light/dark SVG files: GitHub's manual Appearance toggle swaps <picture>
    <source> elements reliably, whereas internal SVG @media queries only follow the OS.
  - GraphQL primary with REST/HTML fallback: GraphQL gives exact 1Y calendar + language
    bytes in a single request when GITHUB_TOKEN is available; fallback enables local
    tokenless previews against public GitHub endpoints.

Outputs (written to OUT_DIR, defaulting to ./dist):
  - hero-light.svg / hero-dark.svg
  - telemetry-light.svg / telemetry-dark.svg
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

USER = os.getenv("GITHUB_USER") or os.getenv("GITHUB_REPOSITORY_OWNER") or "aaryanmax"
TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
OUT_DIR = Path(os.getenv("OUT_DIR", "dist"))

# Dual-theme palette aligned with GitHub's native canvas colors and a single
# Signal Amber accent (#d97706 light / #f59e0b dark) matched to the snake SVGs.
THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#ffffff",
        "surface": "#f6f8fa",
        "border": "#d0d7de",
        "divider": "#e1e4e8",
        "dot": "#d8dee4",
        "ink": "#1f2328",
        "muted": "#57606a",
        "subtle": "#6e7781",
        "amber": "#d97706",
        "status_dot": "#1a7f37",
        "status_bg": "#dafbe1",
        "status_border": "#aceebb",
        "status_text": "#116329",
        "bar_bg": "#eaeef2",
        "other": "#8c959f",
    },
    "dark": {
        "bg": "#0d1117",
        "surface": "#161b22",
        "border": "#30363d",
        "divider": "#21262d",
        "dot": "#21262d",
        "ink": "#e6edf3",
        "muted": "#8b949e",
        "subtle": "#7d8590",
        "amber": "#f59e0b",
        "status_dot": "#3fb950",
        "status_bg": "#12261e",
        "status_border": "#1f4733",
        "status_text": "#56d364",
        "bar_bg": "#21262d",
        "other": "#6e7681",
    },
}

LANG_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "TypeScript": "#3178C6",
    "JavaScript": "#d29922",
    "Jupyter Notebook": "#DA5B0B",
    "HTML": "#e34c26",
    "CSS": "#6f42c1",
    "Shell": "#2da44e",
    "Dockerfile": "#384d54",
    "C": "#555555",
    "R": "#198CE7",
    "Dart": "#00B4AB",
}

# Keep tight horizontal legend labels readable without overflowing the 452px column.
SHORT_LANG_NAMES: dict[str, str] = {
    "Jupyter Notebook": "Jupyter",
    "JavaScript": "JS",
    "TypeScript": "TypeScript",
}

# Exclude boilerplate helper scripts so the stacked bar reflects core application code.
EXCLUDED_LANGS = {"Batchfile", "Makefile", "PowerShell"}

# System font stacks only: external @import fonts are stripped/blocked by GitHub's camo proxy.
SANS = 'ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif'
MONO = 'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace'


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "User-Agent": f"{USER}-profile-assets",
        "Accept": accept,
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return headers


def _http_get(url: str, accept: str = "application/vnd.github+json") -> bytes:
    req = urllib.request.Request(url, headers=_headers(accept))
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def fetch_graphql_stats(user: str) -> dict[str, Any] | None:
    """Fetch 1Y contributions and owned non-fork language bytes via GitHub GraphQL."""
    if not TOKEN:
        return None
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar {
            totalContributions
          }
        }
        repositories(
          first: 100
          ownerAffiliations: OWNER
          privacy: PUBLIC
          isFork: false
          orderBy: {field: PUSHED_AT, direction: DESC}
        ) {
          totalCount
          nodes {
            name
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node {
                  name
                }
              }
            }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": user}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={**_headers(), "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        user_data = data.get("data", {}).get("user")
        if not user_data:
            return None
        contribs = user_data["contributionsCollection"]["contributionCalendar"]["totalContributions"]
        repo_conn = user_data["repositories"]
        lang_bytes: dict[str, int] = {}
        for node in repo_conn.get("nodes", []):
            # Skip the profile README repo itself so it doesn't skew codebase stats.
            if not node or node.get("name") == user:
                continue
            for edge in node.get("languages", {}).get("edges", []):
                lname = edge["node"]["name"]
                if lname in EXCLUDED_LANGS:
                    continue
                lang_bytes[lname] = lang_bytes.get(lname, 0) + int(edge["size"])
        return {
            "contributions": int(contribs),
            "public_repos": int(repo_conn["totalCount"]),
            "lang_bytes": lang_bytes,
        }
    except (urllib.error.URLError, KeyError, ValueError, TimeoutError) as exc:
        print(f"[warn] GraphQL fetch failed, falling back to REST: {exc}", file=sys.stderr)
        return None


def fetch_rest_stats(user: str) -> dict[str, Any]:
    """Tokenless fallback using public contributions HTML and REST repos endpoints."""
    contributions = 0
    try:
        contrib_html = _http_get(
            f"https://github.com/users/{user}/contributions", accept="text/html"
        ).decode("utf-8", errors="ignore")
        m = re.search(r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year", contrib_html)
        if m:
            contributions = int(m.group(1).replace(",", ""))
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        print(f"[warn] Contributions HTML fetch failed: {exc}", file=sys.stderr)

    public_repos = 0
    lang_bytes: dict[str, int] = {}
    try:
        repos = json.loads(
            _http_get(f"https://api.github.com/users/{user}/repos?per_page=100&type=owner").decode(
                "utf-8"
            )
        )
        owned = [r for r in repos if not r.get("fork")]
        public_repos = len(owned)
        for repo in owned:
            if repo.get("name") == user:
                continue
            langs_url = repo.get("languages_url")
            if not langs_url:
                continue
            try:
                langs = json.loads(_http_get(langs_url).decode("utf-8"))
                for lname, size in langs.items():
                    if lname in EXCLUDED_LANGS:
                        continue
                    lang_bytes[lname] = lang_bytes.get(lname, 0) + int(size)
            except (urllib.error.URLError, ValueError, TimeoutError):
                # Best-effort per repo: avoid failing the full card on one transient error.
                continue
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        print(f"[warn] REST repos fetch failed: {exc}", file=sys.stderr)

    return {
        "contributions": contributions,
        "public_repos": public_repos,
        "lang_bytes": lang_bytes,
    }


def compute_top_languages(lang_bytes: dict[str, int], top_n: int = 4) -> list[tuple[str, float]]:
    """Return top_n languages by byte share, rolling up >=1.5% tail into 'Other'."""
    total = sum(lang_bytes.values())
    if total <= 0:
        return [("Python", 100.0)]
    ordered = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)
    top = ordered[:top_n]
    rest = sum(size for _, size in ordered[top_n:])
    result = [(name, (size / total) * 100.0) for name, size in top]
    if rest > 0 and (rest / total) * 100.0 >= 1.5:
        result.append(("Other", (rest / total) * 100.0))
    return result


def render_hero(mode: str) -> str:
    """Render the static 900x184 hero identity card for a given theme ('light'|'dark')."""
    t = THEMES[mode]
    # Suffix IDs by theme mode so two SVGs embedded on one page never collide if inlined.
    pattern_id = f"dotgrid-{mode}"
    clip_id = f"hero-clip-{mode}"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="900" height="184" viewBox="0 0 900 184" role="img" aria-labelledby="hero-title-{mode} hero-desc-{mode}">
  <title id="hero-title-{mode}">Aaryan Kumar — AIML &amp; Full-Stack Engineer</title>
  <desc id="hero-desc-{mode}">B.Tech AIML at USAR, GGSIPU (mid-2028), India. Multimodal AI, agentic systems, and full-stack software. Open to AI/ML roles and open source.</desc>
  <defs>
    <pattern id="{pattern_id}" x="0" y="0" width="24" height="24" patternUnits="userSpaceOnUse">
      <circle cx="1.5" cy="1.5" r="1" fill="{t['dot']}" />
    </pattern>
    <clipPath id="{clip_id}">
      <rect x="0.5" y="0.5" width="899" height="183" rx="12" />
    </clipPath>
  </defs>

  <g clip-path="url(#{clip_id})">
    <rect x="0" y="0" width="900" height="184" fill="{t['surface']}" />
    <rect x="0" y="0" width="900" height="184" fill="url(#{pattern_id})" opacity="0.85" />
    <rect x="0" y="0" width="900" height="3" fill="{t['amber']}" />
  </g>
  <rect x="0.5" y="0.5" width="899" height="183" rx="12" fill="none" stroke="{t['border']}" stroke-width="1" />

  <!-- Top row: Eyebrow + Status Pill -->
  <text x="40" y="50" font-family='{MONO}' font-size="11.5" font-weight="500" letter-spacing="1.4" fill="{t['amber']}">USAR, GGSIPU  &#183;  INDIA  &#183;  MID-2028</text>

  <g transform="translate(646, 31)">
    <rect x="0" y="0" width="214" height="28" rx="14" fill="{t['status_bg']}" stroke="{t['status_border']}" stroke-width="1" />
    <circle cx="16" cy="14" r="4" fill="{t['status_dot']}" />
    <text x="28" y="18.2" font-family='{SANS}' font-size="12" font-weight="600" fill="{t['status_text']}">Open to AI/ML roles &amp; OSS</text>
  </g>

  <!-- Primary Display Name -->
  <text x="40" y="108" font-family='{SANS}' font-size="42" font-weight="700" letter-spacing="-1.2" fill="{t['ink']}">Aaryan Kumar</text>
  <text x="334" y="108" font-family='{MONO}' font-size="14" font-weight="400" fill="{t['subtle']}">@aaryanmax</text>

  <!-- Positioning line -->
  <text x="40" y="142" font-family='{SANS}' font-size="16" font-weight="400" fill="{t['muted']}">Multimodal AI  &#183;  Agentic Systems  &#183;  Full-Stack Engineering</text>

  <!-- Bottom-right domain marker -->
  <text x="860" y="142" text-anchor="end" font-family='{MONO}' font-size="12" fill="{t['subtle']}">aaryankumar.dev</text>
</svg>
"""


def render_telemetry(mode: str, stats: dict[str, Any], updated_utc: str) -> str:
    """Render the 900x122 live GitHub metrics and language mix strip."""
    t = THEMES[mode]
    contribs = f"{stats['contributions']:,}" if stats["contributions"] > 0 else "—"
    repos = f"{stats['public_repos']}" if stats["public_repos"] > 0 else "—"
    langs = compute_top_languages(stats["lang_bytes"], top_n=4)

    bar_x = 408
    bar_y = 58
    bar_w = 452
    bar_h = 10
    clip_id = f"bar-clip-{mode}"

    segments: list[str] = []
    cursor = float(bar_x)
    total_pct = sum(pct for _, pct in langs)
    for idx, (name, pct) in enumerate(langs):
        norm = pct / total_pct if total_pct > 0 else 0
        # Snap the final segment to the exact bar edge to avoid 0.5px rounding gaps.
        seg_w = (bar_w - (cursor - bar_x)) if idx == len(langs) - 1 else max(3.0, bar_w * norm)
        color = t["other"] if name == "Other" else LANG_COLORS.get(name, t["other"])
        segments.append(
            f'<rect x="{cursor:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="{bar_h}" fill="{color}" />'
        )
        cursor += seg_w

    legend_items: list[str] = []
    lx = float(bar_x)
    for name, pct in langs:
        label_name = SHORT_LANG_NAMES.get(name, name)
        label_text = html.escape(f"{label_name} {pct:.0f}%")
        color = t["other"] if name == "Other" else LANG_COLORS.get(name, t["other"])
        legend_items.append(
            f'<circle cx="{lx + 4:.1f}" cy="90" r="3.5" fill="{color}" />'
            f'<text x="{lx + 12:.1f}" y="94" font-family=\'{MONO}\' font-size="11" fill="{t["muted"]}">{label_text}</text>'
        )
        # Approximate monospace glyph advance (6.9px at 11px font) + dot/gap padding.
        lx += 20 + len(f"{label_name} {pct:.0f}%") * 6.9

    lang_summary = ", ".join(f"{SHORT_LANG_NAMES.get(n, n)} {p:.0f}%" for n, p in langs)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="900" height="122" viewBox="0 0 900 122" role="img" aria-labelledby="tel-title-{mode} tel-desc-{mode}">
  <title id="tel-title-{mode}">GitHub Live Snapshot — aaryanmax</title>
  <desc id="tel-desc-{mode}">Contributions in the last year: {html.escape(contribs)}. Public repositories: {html.escape(repos)}. Languages: {html.escape(lang_summary)}. Updated {html.escape(updated_utc)}.</desc>
  <defs>
    <clipPath id="{clip_id}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" />
    </clipPath>
  </defs>

  <rect x="0.5" y="0.5" width="899" height="121" rx="12" fill="{t['bg']}" stroke="{t['border']}" stroke-width="1" />

  <!-- Column 1: Contributions -->
  <text x="40" y="39" font-family='{MONO}' font-size="10.5" font-weight="500" letter-spacing="1.1" fill="{t['subtle']}">CONTRIBUTIONS (1Y)</text>
  <text x="40" y="84" font-family='{SANS}' font-size="34" font-weight="700" letter-spacing="-1" fill="{t['ink']}">{html.escape(contribs)}</text>

  <line x1="226" y1="26" x2="226" y2="96" stroke="{t['divider']}" stroke-width="1" />

  <!-- Column 2: Public Repos -->
  <text x="256" y="39" font-family='{MONO}' font-size="10.5" font-weight="500" letter-spacing="1.1" fill="{t['subtle']}">PUBLIC REPOS</text>
  <text x="256" y="84" font-family='{SANS}' font-size="34" font-weight="700" letter-spacing="-1" fill="{t['ink']}">{html.escape(repos)}</text>

  <line x1="378" y1="26" x2="378" y2="96" stroke="{t['divider']}" stroke-width="1" />

  <!-- Column 3: Language Distribution -->
  <text x="{bar_x}" y="39" font-family='{MONO}' font-size="10.5" font-weight="500" letter-spacing="1.1" fill="{t['subtle']}">CODEBASE MIX (PUBLIC, NON-FORK)</text>
  <text x="860" y="39" text-anchor="end" font-family='{MONO}' font-size="10" fill="{t['subtle']}">Updated {html.escape(updated_utc)}</text>

  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" fill="{t['bar_bg']}" />
  <g clip-path="url(#{clip_id})">
    {"".join(segments)}
  </g>
  {"".join(legend_items)}
</svg>
"""


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    updated_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    stats = fetch_graphql_stats(USER) or fetch_rest_stats(USER)
    print(
        f"Stats for {USER}: contributions={stats['contributions']}, "
        f"public_repos={stats['public_repos']}, langs={list(stats['lang_bytes'].keys())}"
    )

    outputs = {
        "hero-light.svg": render_hero("light"),
        "hero-dark.svg": render_hero("dark"),
        "telemetry-light.svg": render_telemetry("light", stats, updated_utc),
        "telemetry-dark.svg": render_telemetry("dark", stats, updated_utc),
    }

    for filename, content in outputs.items():
        path = OUT_DIR / filename
        path.write_text(content, encoding="utf-8")
        print(f"Wrote {path} ({len(content)} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

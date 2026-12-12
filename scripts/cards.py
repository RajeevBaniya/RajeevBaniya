#!/usr/bin/env python3
"""
cards.py - render GitHub stat and repo cards as SVGs. Stdlib only.

Replaces github-readme-stats / github-profile-trophy / streak-stats, which are
shared public instances that go down (503), run out of quota (402) or time out.
These are files in your own repo, so they render as long as GitHub renders.

    python scripts/cards.py --user RajeevBaniya --out assets

Writes <out>/card-stats-{dark,light}.svg plus one card per repo listed in
assets/projects.json, as <out>/card-<repo>-{dark,light}.svg.

Repo star and fork counts come from the live API on every run. Descriptions come from
projects.json when set, otherwise the repo's own GitHub description.

No token is needed: contributions fall back to the public profile page. One in
$GITHUB_TOKEN raises the API rate limit.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

UA = {"User-Agent": "cards.py"}

NAVY = {
    "bg": "#161B22", "border": "#30363D", "title": "#39D353", "glass": (.07, .035, .015),
    "text": "#E6EDF3", "muted": "#7D8590", "value": "#E6EDF3",
    "accent": "#39D353",
}
LIGHT = {
    "bg": "#FFFFFF", "border": "#D0D7DE", "title": "#1A7F37", "glass": (.6, .05, .02),
    "text": "#1F2328", "muted": "#656D76", "value": "#1F2328",
    "accent": "#1A7F37",
}
THEMES = {"dark": NAVY, "light": LIGHT}

# GitHub linguist colours for the languages likely to show up here
LANG_COLOR = {
    "JavaScript": "#f1e05a", "TypeScript": "#3178c6", "Python": "#3572A5",
    "HTML": "#e34c26", "CSS": "#563d7c", "C++": "#f34b7d", "C": "#555555",
    "Java": "#b07219", "Go": "#00ADD8", "Rust": "#dea584", "Shell": "#89e051",
    "PLpgSQL": "#336790", "Vue": "#41b883", "Ruby": "#701516", "PHP": "#4F5D95",
    "Jupyter Notebook": "#DA5B0B", "SCSS": "#c6538c", "Svelte": "#ff3e00",
}

FALLBACK = ["#39D353", "#39D353", "#2DA44E", "#F59E0B", "#EC4899", "#A78BFA", "#14B8A6", "#F97316"]
FONT = "ui-sans-serif,-apple-system,Segoe UI,Helvetica,Arial,sans-serif"

# Octicon outlines, drawn on a 16x16 grid. These are paths rather than the
# characters U+2605 / U+2442 because those codepoints are missing from a lot of
# system fonts and fall back to a tofu box.
ICON_STAR = ("M8 .25a.75.75 0 01.673.418l1.882 3.815 4.21.612a.75.75 0 01.416 1.279l-3.046 "
             "2.97.719 4.192a.75.75 0 01-1.088.791L8 12.347l-3.766 1.98a.75.75 0 "
             "01-1.088-.79l.72-4.194L.818 6.374a.75.75 0 01.416-1.28l4.21-.611L7.327.668A.75.75 0 018 .25z")
ICON_FORK = ("M5 5.372v.878c0 .414.336.75.75.75h4.5a.75.75 0 00.75-.75v-.878a2.25 2.25 0 "
             "111.5 0v.878a2.25 2.25 0 01-2.25 2.25h-1.5v2.128a2.251 2.251 0 11-1.5 "
             "0V8.5h-1.5A2.25 2.25 0 013.5 6.25v-.878a2.25 2.25 0 111.5 0zM5 3.25a.75.75 0 "
             "10-1.5 0 .75.75 0 001.5 0zm6.75.75a.75.75 0 100-1.5.75.75 0 000 1.5zm-3 "
             "8.75a.75.75 0 100-1.5.75.75 0 000 1.5z")
ICON_REPO = ("M2 2.5A2.5 2.5 0 014.5 0h8.75a.75.75 0 01.75.75v12.5a.75.75 0 01-.75.75h-2.5a.75.75 "
             "0 110-1.5h1.75v-2h-8a1 1 0 00-.714 1.7.75.75 0 01-1.072 1.05A2.495 2.495 0 "
             "012 11.5v-9zm10.5-1V9h-8c-.356 0-.694.074-1 .208V2.5a1 1 0 011-1h8zM5 "
             "12.25v3.25a.25.25 0 00.4.2l1.45-1.087a.25.25 0 01.3 0L8.6 15.7a.25.25 0 "
             "00.4-.2v-3.25a.25.25 0 00-.25-.25h-3.5a.25.25 0 00-.25.25z")


def icon(path, x, y, size, fill):
    s = size / 16
    return (f'<path transform="translate({x:.1f},{y:.1f}) scale({s:.3f})" '
            f'fill="{fill}" d="{path}"/>')


# --------------------------------------------------------------------------- #
# api
# --------------------------------------------------------------------------- #


def rest(path: str, token: str | None):
    req = urllib.request.Request("https://api.github.com" + path, headers=dict(UA))
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def graphql(query: str, variables: dict, token: str):
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request("https://api.github.com/graphql", data=body,
                                 headers={**UA, "Content-Type": "application/json",
                                          "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


CONTRIB_QUERY = """
query($login:String!){
  user(login:$login){
    contributionsCollection{
      contributionCalendar{
        totalContributions
        weeks{ contributionDays{ date contributionCount } }
      }
    }
  }
}
"""


def scrape_days(user: str, year: int | None = None):
    """Public contribution calendar, no token needed: [(date, count)].
    The last 12 months, or one calendar year."""
    import re
    query = f"?from={year}-01-01&to={year}-12-31" if year else ""
    req = urllib.request.Request(f"https://github.com/users/{user}/contributions{query}", headers=UA)
    html = urllib.request.urlopen(req, timeout=30).read().decode()
    dates = dict((i, d) for d, i in re.findall(r'data-date="([\d-]+)"[^>]*?id="([^"]+)"', html))
    days = []
    for i, n in re.findall(r'<tool-tip[^>]*for="([^"]+)"[^>]*>\s*(No|\d+) contribution', html):
        if i in dates:
            days.append((dt.date.fromisoformat(dates[i]), 0 if n == "No" else int(n)))
    return sorted(days)


def contribution_days(user: str, token: str | None):
    """Last year of [(date, count)], sorted, or None. GraphQL with a token,
    otherwise the public contributions page."""
    days = None
    if token:
        try:
            data = graphql(CONTRIB_QUERY, {"login": user}, token)
            cal = data["data"]["user"]["contributionsCollection"]["contributionCalendar"]
            days = sorted((dt.date.fromisoformat(d["date"]), d["contributionCount"])
                          for w in cal["weeks"] for d in w["contributionDays"])
        except Exception as e:  # HTTP error, GraphQL errors, missing keys
            print(f"  graphql contributions unavailable ({e}); trying public page", file=sys.stderr)
    if not days:
        try:
            days = scrape_days(user)
        except Exception as e:
            print(f"  contributions unavailable ({e})", file=sys.stderr)
            return None
    return days or None


def all_time_days(user: str, since: int):
    """[(date, count)] for every year since `since`, or None. All or nothing,
    so a failed year never shows up as a smaller total."""
    try:
        days = []
        for year in range(since, dt.date.today().year + 1):
            got = scrape_days(user, year)
            if not got:
                raise ValueError(f"no calendar for {year}")
            days += got
        return days
    except Exception as e:
        print(f"  all-time contributions unavailable ({e})", file=sys.stderr)
        return None


def streaks(days):
    """(current, longest) streak over sorted [(date, count)]."""
    longest = run = 0
    for _, c in days:
        run = run + 1 if c > 0 else 0
        longest = max(longest, run)

    # Today counts only if it already has activity; an empty today does not
    # break a streak that was alive yesterday.
    current = 0
    for date, c in reversed(days):
        if c > 0:
            current += 1
        elif date != days[-1][0]:
            break
    return current, longest


# --------------------------------------------------------------------------- #
# svg helpers
# --------------------------------------------------------------------------- #


def esc(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def text_width(s: str, size: float) -> float:
    return len(s) * size * 0.53


def wrap(text: str, size: float, max_w: float, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if text_width(trial, size) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
            if len(lines) == max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and words:
        # did everything fit?
        used = len(" ".join(lines).split())
        if used < len(words):
            while lines and text_width(lines[-1] + "…", size) > max_w:
                lines[-1] = lines[-1].rsplit(" ", 1)[0]
            lines[-1] += "…"
    return lines


def frame(w, h, c, body, label):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" role="img" aria-label="{esc(label)}" '
        f'font-family="{FONT}">'
        # Frosted glass: faint green tint, top-left sheen, thin glowing edge.
        f'<defs><linearGradient id="gf" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="{c["glass"][0]}"/>'
        f'<stop offset=".5" stop-color="{c["accent"]}" stop-opacity="{c["glass"][1]}"/>'
        f'<stop offset="1" stop-color="{c["accent"]}" stop-opacity="{c["glass"][2]}"/></linearGradient>'
        f'<linearGradient id="ge" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{c["accent"]}" stop-opacity=".45"/>'
        f'<stop offset=".5" stop-color="{c["accent"]}" stop-opacity=".12"/>'
        f'<stop offset="1" stop-color="{c["accent"]}" stop-opacity=".3"/></linearGradient></defs>'
        f'<rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" '
        f'fill="url(#gf)" stroke="url(#ge)"/>'
        f"{body}</svg>"
    )


# --------------------------------------------------------------------------- #
# cards
# --------------------------------------------------------------------------- #


def render_stats(user, stats, theme):
    c = THEMES[theme]
    pad = 22
    vp = pad + 8  # vertical padding, roomier than the side padding
    # Fixed 2x3 order; a metric that could not be fetched shows an em dash.
    order = ["Contributions (1y)", "Avg per active day", "Longest streak",
             "Public repos", "Active days"]
    have = dict(stats)
    tiles = [(have.get(k, "—"), k) for k in order]
    cols = 3
    rows = (len(tiles) + cols - 1) // cols
    # Height follows the tile count, so the card does not leave a dead band when
    # the contribution tiles are unavailable. Measured off the last row's label
    # baseline rather than a nominal row height.
    rh, W = 46, 480
    H = vp + 52 + (rows - 1) * rh + 17 + vp
    # ponytail: matches the langs card (196); content is centred in the extra height
    extra, H = (196 - H) / 2, 196
    vp += extra
    tw = (W - 2 * pad) / cols

    out = [
        f'<text x="{pad}" y="{vp + 14}" font-size="15" font-weight="700" '
        f'fill="{c["title"]}">{esc(user)}</text>',
        f'<line x1="{pad}" y1="{vp + 26}" x2="{W - pad}" y2="{vp + 26}" '
        f'stroke="{c["border"]}"/>',
    ]
    top = vp + 52
    for i, (value, label) in enumerate(tiles):
        cx = pad + (i % cols) * tw
        cy = top + (i // cols) * rh
        out.append(
            f'<text x="{cx:.0f}" y="{cy:.0f}" font-size="23" font-weight="700" '
            f'fill="{c["value"]}">{esc(value)}</text>'
        )
        out.append(
            f'<text x="{cx:.0f}" y="{cy + 17:.0f}" font-size="10.5" '
            f'fill="{c["muted"]}">{esc(label)}</text>'
        )
    return frame(W, H, c, "".join(out), f"{user} GitHub statistics")


def render_langs(user, langs, theme):
    """langs: [(name, bytes)] sorted desc. Stacked bar plus a two-column legend."""
    c = THEMES[theme]
    pad, W, bar_h = 22, 480, 8
    vp = pad + 8  # vertical padding, roomier than the side padding
    total = sum(b for _, b in langs) or 1
    out = [
        f'<text x="{pad}" y="{vp + 14}" font-size="15" font-weight="700" '
        f'fill="{c["title"]}">Most used languages</text>',
        f'<text x="{W - pad}" y="{vp + 14}" font-size="11" text-anchor="end" '
        f'fill="{c["muted"]}">by bytes of code</text>',
        f'<line x1="{pad}" y1="{vp + 26}" x2="{W - pad}" y2="{vp + 26}" '
        f'stroke="{c["border"]}"/>',
    ]
    bar_w, y = W - 2 * pad, vp + 40
    out.append(f'<clipPath id="b"><rect x="{pad}" y="{y}" width="{bar_w}" height="{bar_h}" rx="4"/></clipPath>')
    x = float(pad)
    segs = []
    for i, (name, b) in enumerate(langs):
        w = bar_w * b / total
        col = LANG_COLOR.get(name, FALLBACK[i % len(FALLBACK)])
        segs.append(f'<rect x="{x:.1f}" y="{y}" width="{w + .5:.1f}" height="{bar_h}" fill="{col}"/>')
        x += w
    out.append(f'<g clip-path="url(#b)">{"".join(segs)}</g>')
    colw = bar_w / 2
    for i, (name, b) in enumerate(langs):
        cx = pad + (i % 2) * colw
        cy = y + 30 + (i // 2) * 22
        col = LANG_COLOR.get(name, FALLBACK[i % len(FALLBACK)])
        out.append(f'<circle cx="{cx + 5:.0f}" cy="{cy - 4}" r="5" fill="{col}"/>')
        out.append(f'<text x="{cx + 17:.0f}" y="{cy}" font-size="12" fill="{c["text"]}">{esc(name)}</text>')
        out.append(f'<text x="{cx + colw - 20:.0f}" y="{cy}" font-size="12" text-anchor="end" '
                   f'fill="{c["muted"]}">{100 * b / total:.1f}%</text>')
    H = y + 30 + ((len(langs) + 1) // 2 - 1) * 22 + 22 + 8
    return frame(W, H, c, "".join(out), f"{user} most used languages")


def render_repo(repo, theme):
    c = THEMES[theme]
    W, H = 420, 132
    pad = 18
    out = []

    out.append(icon(ICON_REPO, pad, pad, 15, c["muted"]))
    out.append(
        f'<text x="{pad + 22}" y="{pad + 12}" font-size="14.5" font-weight="700" '
        f'fill="{c["title"]}">{esc(repo["name"])}</text>'
    )

    desc = repo.get("description") or "No description yet."
    for i, line in enumerate(wrap(desc, 11.5, W - 2 * pad, 3)):
        out.append(
            f'<text x="{pad}" y="{pad + 36 + i * 16}" font-size="11.5" '
            f'fill="{c["text"]}">{esc(line)}</text>'
        )

    fy = H - pad - 2
    x = pad
    if repo.get("language"):
        col = LANG_COLOR.get(repo["language"], c["muted"])
        out.append(f'<circle cx="{x + 5}" cy="{fy - 4}" r="5" fill="{col}"/>')
        out.append(
            f'<text x="{x + 15}" y="{fy}" font-size="11" fill="{c["muted"]}">'
            f'{esc(repo["language"])}</text>'
        )
        x += 15 + text_width(repo["language"], 11) + 18

    for path, count in ((ICON_STAR, repo.get("stars", 0)),
                        (ICON_FORK, repo.get("forks", 0))):
        out.append(icon(path, x, fy - 11, 12, c["muted"]))
        out.append(
            f'<text x="{x + 17}" y="{fy}" font-size="11" fill="{c["muted"]}">'
            f'{count}</text>'
        )
        x += 17 + text_width(str(count), 11) + 18

    return frame(W, H, c, "".join(out), f'{repo["name"]} repository card')


# --------------------------------------------------------------------------- #


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user", required=True)
    p.add_argument("--out", type=Path, default=Path("assets"))
    p.add_argument("--projects", type=Path, default=Path("assets/projects.json"),
                   help="repos to render cards for, with description overrides")
    args = p.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    args.out.mkdir(parents=True, exist_ok=True)

    user = rest(f"/users/{args.user}", token)
    # /users/<u>/repos only ever lists public repos. With a PAT that belongs to
    # this user, /user/repos also lists private ones, so languages and stars
    # reflect all the work rather than just what is public.
    listing = f"/users/{args.user}/repos?per_page=100&type=owner"
    if token:
        try:
            if rest("/user", token)["login"].lower() == args.user.lower():
                listing = "/user/repos?per_page=100&affiliation=owner&visibility=all"
        except Exception as e:
            print(f"  token cannot list private repos ({e}); using public only", file=sys.stderr)
    repos = []
    page = 1
    while True:
        batch = rest(f"{listing}&page={page}", token)
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    owned = [r for r in repos if not r["fork"]]

    tiles = [("Public repos", f"{user['public_repos']:,}")]

    days = contribution_days(args.user, token)
    if days:
        tiles += [("Contributions (1y)", f"{sum(c for _, c in days):,}"),
                  ("Longest streak", f"{streaks(days)[1]:,}")]

    history = all_time_days(args.user, int(user["created_at"][:4]))
    if history:
        total, active = sum(c for _, c in history), sum(c > 0 for _, c in history)
        tiles.append(("Active days", f"{active:,}"))
        if active:
            tiles.append(("Avg per active day", f"{total / active:.1f}"))

    for theme in ("dark", "light"):
        dest = args.out / f"card-stats-{theme}.svg"
        dest.write_text(render_stats(args.user, tiles, theme), encoding="utf-8")
    print(f"wrote card-stats-*.svg  ({len(tiles)} tiles)")

    # Language bar: sum language bytes across owned, non-fork repos.
    totals: dict[str, int] = {}
    for r in owned:
        try:
            for lang, b in rest(f"/repos/{args.user}/{r['name']}/languages", token).items():
                totals[lang] = totals.get(lang, 0) + b
        except (urllib.error.URLError, OSError) as e:
            print(f"  languages for {r['name']} unavailable ({e})", file=sys.stderr)
    top = sorted(totals.items(), key=lambda kv: -kv[1])[:8]
    if top:
        for theme in ("dark", "light"):
            (args.out / f"card-langs-{theme}.svg").write_text(
                render_langs(args.user, top, theme), encoding="utf-8")
        print(f"wrote card-langs-*.svg  ({len(top)} languages)")

    if not args.projects.exists():
        print(f"no {args.projects}, skipping repo cards")
        return
    wanted = json.loads(args.projects.read_text(encoding="utf-8"))["projects"]
    by_name = {r["name"].lower(): r for r in repos}

    for entry in wanted:
        src = by_name.get(entry["repo"].lower())
        if not src:
            print(f"  !! {entry['repo']} not found on the account, skipped")
            continue
        card = {
            "name": src["name"],
            "description": entry.get("description") or src.get("description"),
            "language": entry.get("language") or src.get("language"),
            "stars": src["stargazers_count"],
            "forks": src["forks_count"],
        }
        for theme in ("dark", "light"):
            dest = args.out / f"card-{src['name']}-{theme}.svg"
            dest.write_text(render_repo(card, theme), encoding="utf-8")
        print(f"wrote card-{src['name']}-*.svg  "
              f"({card['stars']}star {card['forks']}fork {card['language']})")


if __name__ == "__main__":
    main()

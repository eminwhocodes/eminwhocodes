# /// script
# requires-python = ">=3.10"
# dependencies = ["resvg-py>=0.2"]
# ///
"""Generate the dark/cyan profile stats cards with the authenticated `gh` CLI.

Port of generate-stats.ps1 so it runs anywhere (macOS, Linux, Windows, CI).
Pulls personal OWNER repos + every org the token can list (paginated).
Aggregate only: repo names and private/public split are never written to the cards.

Usage:
    uv run scripts/generate_stats.py          # writes assets/*.svg + activity-graph.png
    uv run scripts/generate_stats.py --push   # also commits + pushes if changed

Auth: whatever `gh` uses (GH_TOKEN env in CI, keyring locally). Needs `repo` + `read:org`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
FONT = "Segoe UI, Helvetica, Arial, sans-serif"
MAX_PER_REPO = 400


def gql(query: str, **variables: str) -> dict:
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-f", f"{k}={v}"]
    last = ""
    for attempt in range(3):
        proc = subprocess.run(args, capture_output=True, text=True)
        if proc.returncode == 0:
            data = json.loads(proc.stdout)
            if data.get("errors"):
                raise RuntimeError("GraphQL errors: " + "; ".join(e.get("message", "") for e in data["errors"]))
            return data
        last = (proc.stdout + proc.stderr).strip()
        if "Bad credentials" in last or "401" in last:
            break
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"gh graphql failed: {last}")


def fmt_num(x: float) -> str:
    """Match PowerShell's default number formatting (45.0 -> 45, 12.5 -> 12.5)."""
    return str(int(x)) if float(x).is_integer() else str(x)


REPO_FIELDS = """
nodes {
  nameWithOwner
  isPrivate
  owner { login }
  stargazerCount
  languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
    edges { size node { name color } }
  }
  defaultBranchRef {
    target {
      ... on Commit {
        history(author: { id: $authorId }) { totalCount }
      }
    }
  }
}
pageInfo { hasNextPage endCursor }
"""


def collect() -> dict:
    meta = gql(
        "query { viewer { id login followers { totalCount } contributionsCollection { totalCommitContributions "
        "restrictedContributionsCount totalPullRequestContributions totalIssueContributions "
        "totalRepositoriesWithContributedCommits contributionCalendar { totalContributions } } "
        "organizations(first: 50) { nodes { login } } } }"
    )["data"]["viewer"]
    author_id = meta["id"]
    repos: dict[str, dict] = {}

    def add_nodes(nodes, source):
        for n in nodes or []:
            if not n or not n.get("nameWithOwner"):
                continue
            key = n["nameWithOwner"]
            if key in repos:
                continue
            commits = 0
            target = (n.get("defaultBranchRef") or {}).get("target") or {}
            if target.get("history"):
                commits = int(target["history"]["totalCount"])
            repos[key] = {
                "source": source,
                "private": bool(n.get("isPrivate")),
                "stars": int(n.get("stargazerCount") or 0),
                "commits": commits,
                "languages": ((n.get("languages") or {}).get("edges")) or [],
            }

    # Personal repos (OWNER)
    cursor = None
    while True:
        if cursor:
            q = ("query ($authorId: ID!, $after: String!) { viewer { repositories(first: 50, after: $after, "
                 f"ownerAffiliations: [OWNER], isFork: false) {{ totalCount {REPO_FIELDS} }} }} }}")
            page = gql(q, authorId=author_id, after=cursor)
        else:
            q = ("query ($authorId: ID!) { viewer { repositories(first: 50, ownerAffiliations: [OWNER], "
                 f"isFork: false) {{ totalCount {REPO_FIELDS} }} }} }}")
            page = gql(q, authorId=author_id)
        conn = page["data"]["viewer"]["repositories"]
        add_nodes(conn["nodes"], "personal")
        cursor = conn["pageInfo"]["endCursor"] if conn["pageInfo"]["hasNextPage"] else None
        if not cursor:
            break

    # Every organization (viewer.repositories misses most org repos)
    for org in [o["login"] for o in meta["organizations"]["nodes"]]:
        cursor, fetched, total = None, 0, 0
        while True:
            if cursor:
                q = ("query ($authorId: ID!, $org: String!, $after: String!) { organization(login: $org) { "
                     f"repositories(first: 30, after: $after, isFork: false) {{ totalCount {REPO_FIELDS} }} }} }}")
                page = gql(q, authorId=author_id, org=org, after=cursor)
            else:
                q = ("query ($authorId: ID!, $org: String!) { organization(login: $org) { "
                     f"repositories(first: 30, isFork: false) {{ totalCount {REPO_FIELDS} }} }} }}")
                page = gql(q, authorId=author_id, org=org)
            if not page["data"].get("organization"):
                print("WARN: cannot read an organization", file=sys.stderr)
                break
            conn = page["data"]["organization"]["repositories"]
            total = int(conn["totalCount"])
            add_nodes(conn["nodes"], "org")
            fetched += len(conn["nodes"] or [])
            cursor = conn["pageInfo"]["endCursor"] if conn["pageInfo"]["hasNextPage"] else None
            if not cursor:
                break
        # Log counts only, never names (CI logs of a public repo are public).
        print(f"org api_total={total} fetched_nodes={fetched}")

    # Last-year daily heatmap from authored commits (includes private/org)
    today = datetime.now(timezone.utc).date()
    try:
        since = today.replace(year=today.year - 1)
    except ValueError:  # Feb 29 -> Feb 28, same as .NET AddYears(-1)
        since = today.replace(year=today.year - 1, day=28)
    since_iso = since.strftime("%Y-%m-%dT00:00:00Z")
    day_counts: dict[str, int] = {}
    events = 0
    hq = ("query ($owner: String!, $name: String!, $authorId: ID!, $since: GitTimestamp!{after_decl}) {{ "
          "repository(owner: $owner, name: $name) {{ defaultBranchRef {{ target {{ ... on Commit {{ "
          "history(author: {{id: $authorId}}, since: $since{after_arg}, first: 100) {{ nodes {{ committedDate }} "
          "pageInfo {{ hasNextPage endCursor }} }} }} }} }} }} }}")
    for key in sorted(repos):
        owner, _, name = key.partition("/")
        cursor, got = None, 0
        while True:
            try:
                if cursor:
                    page = gql(hq.format(after_decl=", $after: String!", after_arg=", after: $after"),
                               owner=owner, name=name, authorId=author_id, since=since_iso, after=cursor)
                else:
                    page = gql(hq.format(after_decl="", after_arg=""),
                               owner=owner, name=name, authorId=author_id, since=since_iso)
            except RuntimeError:
                print("WARN: history skipped for one repo", file=sys.stderr)
                break
            target = ((page["data"].get("repository") or {}).get("defaultBranchRef") or {}).get("target") or {}
            hist = target.get("history")
            if not hist:
                break
            for node in hist["nodes"] or []:
                if not node.get("committedDate"):
                    continue
                d = datetime.fromisoformat(node["committedDate"].replace("Z", "+00:00")).astimezone(timezone.utc)
                k = d.strftime("%Y-%m-%d")
                day_counts[k] = day_counts.get(k, 0) + 1
                events += 1
                got += 1
            if got >= MAX_PER_REPO:
                break
            cursor = hist["pageInfo"]["endCursor"] if hist["pageInfo"]["hasNextPage"] else None
            if not cursor:
                break

    return {"login": meta["login"], "repos": repos, "since": since, "day_counts": day_counts, "events": events}


def heat_color(count: int, mx: int) -> str:
    if count < 0:
        return "#0b1220"
    if count == 0:
        return "#1e293b"
    t = min(1.0, count / mx)
    if t < 0.25:
        return "#0e4429"
    if t < 0.5:
        return "#006d32"
    if t < 0.75:
        return "#26a641"
    return "#39d353"


def render(data: dict) -> dict[str, str]:
    repos = data["repos"]
    stars = sum(r["stars"] for r in repos.values())
    total_commits = sum(r["commits"] for r in repos.values())
    personal_commits = sum(r["commits"] for r in repos.values() if r["source"] == "personal")
    org_commits = total_commits - personal_commits
    repo_total = len(repos)
    private_count = sum(1 for r in repos.values() if r["private"])
    print(f"repos_unique={repo_total} private={private_count} commits_all={total_commits} "
          f"personal_commits={personal_commits} org_commits={org_commits}")

    lang_map: dict[str, dict] = {}
    for r in repos.values():
        for e in r["languages"]:
            name = (e.get("node") or {}).get("name")
            if not name:
                continue
            entry = lang_map.setdefault(name, {"size": 0, "color": e["node"].get("color")})
            entry["size"] += int(e["size"])
            if e["node"].get("color"):
                entry["color"] = e["node"]["color"]
    langs = sorted(lang_map.items(), key=lambda kv: -kv[1]["size"])[:6]
    total_lang = sum(v["size"] for _, v in langs) or 1

    # --- stats card ---
    stats_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="420" height="140" viewBox="0 0 420 140" role="img" aria-label="GitHub stats">
  <rect width="420" height="140" rx="8" fill="#0b1220"/>
  <rect x="0" y="0" width="420" height="3" fill="#22d3ee"/>
  <text x="24" y="36" font-family="{FONT}" font-size="16" font-weight="700" fill="#22d3ee">{escape(data['login'])}'s GitHub Stats</text>
  <g font-family="{FONT}" font-size="15" fill="#e2e8f0">
    <text x="24" y="72">Total Stars</text><text x="300" y="72" fill="#22d3ee" font-weight="600">{stars}</text>
    <text x="24" y="100">Total Commits</text><text x="300" y="100" fill="#22d3ee" font-weight="600">{total_commits}</text>
    <text x="24" y="128">Repositories</text><text x="300" y="128" fill="#22d3ee" font-weight="600">{repo_total}</text>
  </g>
</svg>
"""

    # --- languages card ---
    y = 72
    rows = []
    for name, v in langs:
        color = v["color"] or "#22d3ee"
        pct = round(100.0 * v["size"] / total_lang, 1)
        bar_w = max(4, round(220 * v["size"] / total_lang))
        rows.append(f"""  <text x="24" y="{y}" font-family="{FONT}" font-size="13" fill="#e2e8f0">{escape(name)}</text>
  <text x="370" y="{y}" text-anchor="end" font-family="{FONT}" font-size="12" fill="#94a3b8">{fmt_num(pct)}%</text>
  <rect x="24" y="{y + 6}" width="220" height="6" rx="3" fill="#1e293b"/>
  <rect x="24" y="{y + 6}" width="{bar_w}" height="6" rx="3" fill="{color}"/>""")
        y += 28
    lh = max(195, y + 16)
    langs_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="420" height="{lh}" viewBox="0 0 420 {lh}" role="img" aria-label="Top languages">
  <rect width="420" height="{lh}" rx="8" fill="#0b1220"/>
  <rect x="0" y="0" width="420" height="3" fill="#22d3ee"/>
  <text x="24" y="38" font-family="{FONT}" font-size="16" font-weight="700" fill="#22d3ee">Top Languages</text>
{chr(10).join(rows)}
</svg>
"""

    # --- activity card ---
    since = data["since"]
    today = datetime.now(timezone.utc).date()
    start = since
    while start.weekday() != 6:  # back to Sunday
        start -= timedelta(days=1)
    weeks = []
    cur = start
    while cur <= today:
        week = []
        for i in range(7):
            d = cur + timedelta(days=i)
            cnt = data["day_counts"].get(d.isoformat(), 0)
            if d < since or d > today:
                cnt = -1
            week.append((d, cnt))
        weeks.append(week)
        cur += timedelta(days=7)
    max_day = max([1] + [c for w in weeks for _, c in w])

    # grid_y leaves room for title, subtitle and month labels without overlap
    cell, gap, grid_x, grid_y = 12, 3, 48, 86
    cells, months = [], []
    starts = []  # (week index, label) where a new month begins
    for wi, week in enumerate(weeks):
        first = week[0][0]
        if not starts or first.month != weeks[starts[-1][0]][0][0].month:
            starts.append((wi, first.strftime("%b")))
    for i, (wi, label) in enumerate(starts):
        # GitHub-style: skip a label when the next month starts within 3 weeks (avoids "DecJan" clashes)
        if i + 1 < len(starts) and starts[i + 1][0] - wi < 3:
            continue
        x = grid_x + wi * (cell + gap)
        months.append(f'<text x="{x}" y="{grid_y - 10}" font-family="{FONT}" font-size="11" fill="#94a3b8">{label}</text>')
    for wi, week in enumerate(weeks):
        for di, (_, cnt) in enumerate(week):
            x = grid_x + wi * (cell + gap)
            yy = grid_y + di * (cell + gap)
            cells.append(f'<rect x="{x}" y="{yy}" width="{cell}" height="{cell}" rx="2" fill="{heat_color(cnt, max_day)}"/>')

    step = cell + gap
    day_labels = (
        f'  <text x="28" y="{grid_y + 10}" font-family="{FONT}" font-size="10" fill="#94a3b8">Mon</text>\n'
        f'  <text x="28" y="{grid_y + 10 + 2 * step}" font-family="{FONT}" font-size="10" fill="#94a3b8">Wed</text>\n'
        f'  <text x="28" y="{grid_y + 10 + 4 * step}" font-family="{FONT}" font-size="10" fill="#94a3b8">Fri</text>'
    )
    gw = max(900, grid_x + len(weeks) * step + 24)
    heat_bottom = grid_y + 7 * step + 8
    legend_y = heat_bottom + 18
    bar_track = max(400, gw - 310)  # leaves room for 5-6 digit totals at the right edge
    bar_max = max(1, total_commits)
    personal_w = max(8, round(bar_track * personal_commits / bar_max))
    org_w = max(8, round(bar_track * org_commits / bar_max))
    personal_pct = round(100.0 * personal_commits / total_commits, 1) if total_commits else 0
    org_pct = round(100.0 * org_commits / total_commits, 1) if total_commits else 0
    b0 = legend_y + 40
    b1 = b0 + 46
    b2 = b1 + 46
    ah = b2 + 50
    year_label = f"{data['events']:,}"
    t = f'font-family="{FONT}"'

    activity_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{gw}" height="{ah}" viewBox="0 0 {gw} {ah}" role="img" aria-label="Contribution activity">
  <rect width="{gw}" height="{ah}" rx="12" fill="#0b1220"/>
  <rect x="0" y="0" width="{gw}" height="3" fill="#22d3ee"/>
  <text x="28" y="36" {t} font-size="18" font-weight="700" fill="#e2e8f0">{year_label} commits in the last year</text>
  <text x="28" y="54" {t} font-size="11" fill="#94a3b8">Daily authored commits across personal + organization repos (includes private)</text>
{chr(10).join(months)}
{day_labels}
{chr(10).join(cells)}
  <text x="28" y="{legend_y}" {t} font-size="11" fill="#94a3b8">Less</text>
  <rect x="60" y="{legend_y - 10}" width="12" height="12" rx="2" fill="#1e293b"/>
  <rect x="76" y="{legend_y - 10}" width="12" height="12" rx="2" fill="#0e4429"/>
  <rect x="92" y="{legend_y - 10}" width="12" height="12" rx="2" fill="#006d32"/>
  <rect x="108" y="{legend_y - 10}" width="12" height="12" rx="2" fill="#26a641"/>
  <rect x="124" y="{legend_y - 10}" width="12" height="12" rx="2" fill="#39d353"/>
  <text x="142" y="{legend_y}" {t} font-size="11" fill="#94a3b8">More</text>

  <text x="28" y="{b0 - 16}" {t} font-size="13" font-weight="700" fill="#22d3ee">All-time authored commits</text>
  <text x="28" y="{b0 + 12}" {t} font-size="14" fill="#e2e8f0">Personal</text>
  <text x="160" y="{b0 + 12}" {t} font-size="12" fill="#64748b">{fmt_num(personal_pct)}%</text>
  <rect x="220" y="{b0}" width="{bar_track}" height="14" rx="7" fill="#1e293b"/>
  <rect x="220" y="{b0}" width="{personal_w}" height="14" rx="7" fill="#22d3ee"/>
  <text x="{gw - 28}" y="{b0 + 12}" text-anchor="end" {t} font-size="14" font-weight="700" fill="#22d3ee">{personal_commits}</text>

  <text x="28" y="{b1 + 12}" {t} font-size="14" fill="#e2e8f0">Organization</text>
  <text x="160" y="{b1 + 12}" {t} font-size="12" fill="#64748b">{fmt_num(org_pct)}%</text>
  <rect x="220" y="{b1}" width="{bar_track}" height="14" rx="7" fill="#1e293b"/>
  <rect x="220" y="{b1}" width="{org_w}" height="14" rx="7" fill="#38bdf8"/>
  <text x="{gw - 28}" y="{b1 + 12}" text-anchor="end" {t} font-size="14" font-weight="700" fill="#38bdf8">{org_commits}</text>

  <text x="28" y="{b2 + 12}" {t} font-size="14" fill="#e2e8f0">Total</text>
  <rect x="220" y="{b2}" width="{bar_track}" height="14" rx="7" fill="#1e293b"/>
  <rect x="220" y="{b2}" width="{bar_track}" height="14" rx="7" fill="#67e8f9"/>
  <text x="{gw - 28}" y="{b2 + 12}" text-anchor="end" {t} font-size="14" font-weight="700" fill="#67e8f9">{total_commits}</text>
</svg>
"""
    print(f"commits={total_commits} stars={stars} repos={repo_total} year_events={data['events']} "
          f"langs={[n for n, _ in langs]}")
    return {"stats.svg": stats_svg, "top-langs.svg": langs_svg, "activity-graph.svg": activity_svg}


def write_png(svg: str, out: Path) -> None:
    import resvg_py

    out.write_bytes(bytes(resvg_py.svg_to_bytes(svg_string=svg)))


FILES = ["assets/stats.svg", "assets/top-langs.svg", "assets/activity-graph.svg", "assets/activity-graph.png"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="commit + push changed cards")
    args = ap.parse_args()

    ASSETS.mkdir(exist_ok=True)
    svgs = render(collect())
    for name, body in svgs.items():
        (ASSETS / name).write_text(body, encoding="utf-8")
    # README embeds the PNG (GitHub's camo renders it everywhere, incl. mobile).
    write_png(svgs["activity-graph.svg"], ASSETS / "activity-graph.png")
    print("Wrote " + ", ".join(FILES))

    if args.push:
        subprocess.run(["git", "-C", str(ROOT), "add", *FILES], check=True)
        if subprocess.run(["git", "-C", str(ROOT), "diff", "--cached", "--quiet"]).returncode == 0:
            print("No stats changes to commit.")
            return 0
        subprocess.run(["git", "-C", str(ROOT), "commit", "-m",
                        "chore: refresh profile stats cards (private+public aggregate)"], check=True)
        subprocess.run(["git", "-C", str(ROOT), "push", "origin", "HEAD"], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

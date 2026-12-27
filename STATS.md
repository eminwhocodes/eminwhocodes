# Private + public + org stats on the profile README

Public mirrors (vercel demos) **cannot** see your private or org repos. This profile uses **local SVG cards** generated with a token that can.

## How it works

1. `scripts/generate_stats.py` calls GitHub GraphQL through `gh` (your session locally, a PAT in CI).
2. It writes aggregate cards to `assets/stats.svg`, `assets/top-langs.svg`, `assets/activity-graph.svg` and renders `assets/activity-graph.png` (the README embeds the PNG).
3. Language totals include **private/org** code size — **repo names are never written** (not in the cards, not in the CI log).
4. README embeds those local files (no third-party stats host required).

`scripts/generate-stats.ps1` is the original Windows version; it does not render the PNG. Prefer the Python script.

## One-time setup (auto refresh)

1. GitHub → Settings → Developer settings → **Personal access tokens (classic)**.
2. Generate a token with **`repo`** and **`read:org`** scopes. Pick an expiry you will remember (the old token expired in Sept 2026 and the cards froze).
3. Org access: for SAML SSO orgs use **Configure SSO → Authorize** on the token row. Without SSO the button does not appear; that is normal.
4. Open https://github.com/eminwhocodes/eminwhocodes/settings/secrets/actions
5. New secret name: **`STATS_TOKEN`** → paste the token.
6. Actions → **Refresh profile stats** → **Enable workflow** (GitHub disables scheduled workflows after 60 days without activity) → **Run workflow**.

The workflow runs weekly (Monday 06:00 UTC) on `ubuntu-latest`. Each run that changes a card commits, which also keeps the schedule from being disabled for inactivity.

## Manual refresh (any OS)

```bash
uv run scripts/generate_stats.py          # writes the cards
uv run scripts/generate_stats.py --push   # also commits + pushes if changed
```

Uses your logged-in `gh` session (`gh auth login`, scopes `repo` + `read:org`).

## Contribution graph on the profile page

README cards ≠ the green contribution calendar.

To show private squares on https://github.com/eminwhocodes :

**Profile → Settings → Contributions & activity → Include private contributions on my profile**

## Optional: official github-readme-stats look

If you prefer the classic anuraghazra cards instead of local SVGs:

1. Fork https://github.com/anuraghazra/github-readme-stats  
2. Deploy to Vercel; set env `PAT_1` to the same classic PAT.  
3. Point README `<img src>` hosts to your Vercel URL.

Local SVGs already cover the private/public aggregate need without Vercel.

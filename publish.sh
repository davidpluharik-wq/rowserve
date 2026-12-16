#!/usr/bin/env bash
# Publish rowserve 0.1.0 to github.com/davidpluharik-wq/rowserve.
#
# Safe to run twice: each step checks whether it already happened. It never
# force-pushes and never touches any other repository.

set -euo pipefail

cd "$(dirname "$0")"

REPO="davidpluharik-wq/rowserve"
DESCRIPTION="Embedded SQLite-backed JSON key-value store with TTL, atomic batch writes, bearer auth, rate limits and an HTTP API."
TOPICS='{"names":["key-value","sqlite","http-api","json","ttl","rate-limiting","cli","store"]}'
TAG="v0.1.0"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()  { printf '  ok  %s\n' "$*"; }
skip() { printf '  --  %s\n' "$*"; }

say "Checking local repository"
if [ "$(git branch --show-current)" != "main" ] || [ -n "$(git status --porcelain)" ]; then
  echo "  Publish requires main with all changes committed." >&2
  exit 1
fi
EXPECTED_REMOTE="https://github.com/$REPO.git"
if [ "$(git remote get-url --push origin)" != "$EXPECTED_REMOTE" ]; then
  echo "  Expected origin push URL: $EXPECTED_REMOTE" >&2
  exit 1
fi
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  if [ "$(git rev-parse "$TAG^{commit}")" != "$(git rev-parse HEAD)" ]; then
    echo "  $TAG points to a different commit; review the release version before publishing." >&2
    exit 1
  fi
fi

say "Checking authentication"
LOGIN=$(gh api user --jq .login)
if [ "$LOGIN" != "davidpluharik-wq" ]; then
  echo "  Logged in as $LOGIN, expected davidpluharik-wq." >&2
  echo "  Run: gh auth login -h github.com" >&2
  exit 1
fi
ok "authenticated as $LOGIN"

say "Checking the repository exists"
if gh repo view "$REPO" >/dev/null 2>&1; then
  ok "repository exists"
else
  gh repo create "$REPO" --public --description "$DESCRIPTION"
  ok "created public repository $REPO"
fi

say "Pushing main"
git push -u origin main
ok "main pushed"

say "Setting repository metadata"
DESCRIPTION_JSON=${DESCRIPTION//\\/\\\\}
gh api -X PATCH "repos/$REPO" -f description="$DESCRIPTION_JSON" >/dev/null
ok "description set"
gh api -X PUT "repos/$REPO/topics" --input - <<<"$TOPICS" >/dev/null
ok "8 topics set"

say "Tagging $TAG"
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  skip "tag $TAG already exists locally"
else
  git tag -a "$TAG" -m "rowserve 0.1.0"
  ok "tagged $TAG"
fi
git push origin "$TAG"
ok "tag pushed"

say "Creating the release"
if gh release view "$TAG" -R "$REPO" >/dev/null 2>&1; then
  skip "release $TAG already exists"
else
  gh release create "$TAG" --verify-tag -R "$REPO" --title "rowserve 0.1.0" --notes-file - <<'NOTES'
First release. Embedded SQLite-backed JSON key-value store with an offline
CLI and a standard-library HTTP API; zero runtime dependencies.

### What it does

- `rowserve init DB`, `get DB KEY`, `put DB KEY JSON [--ttl N]`, `delete DB KEY`,
  `list DB [--prefix P] [--limit N]`, `batch DB FILE`, `stats DB` and `token`
  manage one SQLite database file offline; `--json` prints machine-readable
  output.
- `rowserve serve DB [--host H] [--port P] [--token-file FILE]` runs the JSON
  API: `GET/PUT/DELETE /v1/kv/{key}`, `GET /v1/kv?prefix=&limit=`,
  `POST /v1/batch`, `GET /v1/stats` and unauthenticated `GET /healthz`.
- Values are canonical JSON with per-key TTL in seconds, lazy expiry and
  revisions that reset after expiry or deletion.
- Batches of up to 500 `put`, `get` and `delete` operations are validated up
  front and applied atomically in one SQLite transaction.

### Notes

- Python 3.9+, zero runtime dependencies, MIT licensed.
- Bearer tokens come from `--token-file` or `ROWSERVE_TOKEN`; `--no-auth` is
  allowed on loopback hosts only. Tokens are never logged or stored.
- Per-client fixed-window rate limits (default 120 requests per 60 seconds)
  return `429` with `Retry-After`; configure with `--rate-limit` and
  `--rate-window`.
- Plain HTTP/1.1 only: no TLS, no CORS, no multi-process rate limiting and no
  conditional writes.
NOTES
  ok "release published"
fi

say "Done"
printf '  repo     https://github.com/%s\n' "$REPO"
printf '  release  https://github.com/%s/releases/tag/%s\n' "$REPO" "$TAG"
printf '  actions  https://github.com/%s/actions\n' "$REPO"
cat <<'NEXT'

Next: wait for CI to finish on Python 3.9, 3.11, 3.13 and 3.14. Once it is green,
add this line under the first heading in README.md and commit:

  [![CI](https://github.com/davidpluharik-wq/rowserve/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/davidpluharik-wq/rowserve/actions/workflows/ci.yml)

Only add the badge if the run passed; a red badge is worse than no badge.
NEXT

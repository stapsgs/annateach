#!/bin/bash
# Publish a version: ./release.sh 1.2.3   (first describe it at the top of CHANGELOG.md)
set -euo pipefail
cd "$(dirname "$0")"
v="${1:-}"
[[ "$v" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Usage: ./release.sh 1.2.3"; exit 1; }
[ "$(git branch --show-current)" = main ] || { echo "Switch to main first."; exit 1; }
grep -q "^## $v\$" CHANGELOG.md || { echo "Add a section '## $v' to CHANGELOG.md first."; exit 1; }
git fetch -q --tags origin
git rev-parse -q --verify "refs/tags/v$v" >/dev/null && { echo "v$v already exists."; exit 1; }
echo "VERSION = \"$v\"" > src/version.py
.venv/bin/python tools/make_docs.py
(cd src && ../.venv/bin/python -W ignore -m unittest)
new="$(git ls-files --others --exclude-standard)"
[ -z "$new" ] || { echo "New files are not published automatically. Add them with 'git add' or remove them:"; echo "$new"; exit 1; }
git add -u
found=0; git grep --cached -lE '[0-9]{8,10}:[A-Za-z0-9_-]{35}|sk-[A-Za-z0-9_-]{20,}' || found=$?      # file names only
[ "$found" = 1 ] || { echo "Token check failed, or these files look like they hold a token or key. Nothing was published."; exit 1; }
git status --short
git diff --cached --quiet || git commit -qm "Release $v"
git tag "v$v"
git push origin main "v$v"
echo "GitHub is building v$v: https://github.com/stapsgs/annateach/actions"

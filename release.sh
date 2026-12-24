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
git add -A
git status --short
git diff --cached --quiet || git commit -qm "Release $v"
git tag "v$v"
git push origin main "v$v"
echo "GitHub is building v$v: https://github.com/stapsgs/annateach/actions"

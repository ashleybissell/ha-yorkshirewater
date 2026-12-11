#!/usr/bin/env bash
# Usage: scripts/set_owner.sh <github-username> [repo-name]
# Fills in the GitHub username in manifest.json and the README.
set -euo pipefail
owner="${1:?usage: set_owner.sh <github-username> [repo-name]}"
repo="${2:-ha-yorkshire-water}"
cd "$(dirname "$0")/.."
sed -i "s#OWNER/ha-yorkshire-water#${owner}/${repo}#g; s#@OWNER#@${owner}#g" \
  custom_components/yorkshire_water/manifest.json README.md
sed -i "s#Copyright (c) 2026 Ashley#Copyright (c) 2026 ${owner}#" LICENSE || true
grep -n "OWNER" -r custom_components README.md && echo "OWNER still present" || echo "done"

#!/usr/bin/env bash
# Deploy to a Hugging Face Docker Space (free, no card).
# Hugging Face reads its settings from a YAML header in README.md. This pushes the current
# commit plus one extra commit that adds that header, so the GitHub README stays clean.
# Usage: bash scripts/push_hf_space.sh https://huggingface.co/spaces/<user>/<space>
set -euo pipefail
SPACE_URL="${1:?usage: bash scripts/push_hf_space.sh https://huggingface.co/spaces/<user>/<space>}"
TMP="$(mktemp -d)"
git worktree add -q --detach "$TMP" HEAD
trap 'git worktree remove --force "$TMP"' EXIT
cd "$TMP"
{ printf -- '---\ntitle: Resolver Agent Platform\nemoji: 🛠️\ncolorFrom: indigo\ncolorTo: blue\nsdk: docker\napp_port: 8000\npinned: false\n---\n\n'; cat README.md; } > README.hf
mv README.hf README.md
git add README.md
git commit -q -m "Hugging Face Space config"
git push --force "$SPACE_URL" HEAD:main

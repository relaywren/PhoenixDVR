#!/usr/bin/env bash
# Mirror GitHub releases (notes + uploaded assets) from upstream into your fork.
# Safe to re-run: releases that already exist in the fork are skipped.
set -eo pipefail
UPSTREAM="smd81734/PhoenixDVR"
FORK="relaywren/PhoenixDVR"
WORK="${WORK:-./release-mirror}"     # local copy is kept here too
shopt -s nullglob

gh release list -R "$UPSTREAM" --limit 1000 \
  --json tagName,isPrerelease -q '.[] | "\(.tagName) \(.isPrerelease)"' |
while read -r TAG PRE; do
  if gh release view "$TAG" -R "$FORK" >/dev/null 2>&1; then
    echo "skip $TAG (already mirrored)"; continue
  fi
  DIR="$WORK/assets/$TAG"; mkdir -p "$DIR"
  gh release download "$TAG" -R "$UPSTREAM" -D "$DIR" --skip-existing || true  # releases with no assets
  gh release view "$TAG" -R "$UPSTREAM" --json body -q .body > "$WORK/$TAG.notes.md"
  TITLE=$(gh release view "$TAG" -R "$UPSTREAM" --json name -q .name)
  FLAGS=(); [ "$PRE" = "true" ] && FLAGS+=(--prerelease)
  FILES=("$DIR"/*)
  gh release create "$TAG" -R "$FORK" --verify-tag \
    --title "${TITLE:-$TAG}" --notes-file "$WORK/$TAG.notes.md" \
    "${FLAGS[@]}" "${FILES[@]}"
  echo "mirrored $TAG"
done

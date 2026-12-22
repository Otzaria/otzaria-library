#!/usr/bin/env bash
# Fill a working tree with what a manual-links refresh reads, and not the books:
# the root files and every links root of the config committed at the tree's own HEAD.
#
# usage: checkout_links_roots.sh <working tree>
#
# The roots come from that HEAD and never from an earlier checkout, because main may
# have moved in between.  Roots declared `absent` are included: a root that is back on
# main must be seen by the same checks that see it in a full checkout.
#
# Anything unexpected ends in the full checkout, which is only slower.
set -euo pipefail
tree="${1:?working tree is required}"
state_files=(manual_links_sync.json manual_links_lineage.json)

full_checkout() {
  echo "::warning::$1; checking out the full tree instead"
  git -C "$tree" sparse-checkout disable
  git -C "$tree" reset -q --hard
  exit 0
}

read_roots() {
  git -C "$tree" show HEAD:manual_links_sync.json | jq -er '
    .links_roots | if type == "array" and length > 0 then .[].path else error("no links_roots") end
    | if type == "string" and test("^[^-/\\n][^\\n]*[^/\\n]$") then . else error("unusable links root") end'
}

# checkout_paths <pattern>...: the missing blobs arrive in one lazy fetch, which has
# none of the retries that actions/checkout has.
checkout_paths() {
  local attempt
  for attempt in 1 2 3; do
    if printf '%s\n' "$@" | git -C "$tree" sparse-checkout set --cone --stdin &&
        git -C "$tree" checkout -q; then
      return 0
    fi
    [ "$attempt" = 3 ] || sleep $((attempt * 10))
  done
  return 1
}

git -C "$tree" cat-file -e HEAD:manual_links_lineage.json 2> /dev/null ||
  full_checkout "HEAD has no manual_links_lineage.json"
roots_text="$(read_roots)" || full_checkout "cannot read the links roots of HEAD"
mapfile -t roots <<< "$roots_text"
checkout_paths .github "${roots[@]}" || full_checkout "the sparse checkout failed"

# The proof that nothing is missing: Git's list of these paths against the disk.
present=()
for path in "${state_files[@]}" "${roots[@]}"; do
  if [ -e "$tree/$path" ] || [ -L "$tree/$path" ]; then present+=("$path"); fi
done
committed="$(git -C "$tree" ls-tree -r -z --name-only HEAD -- "${state_files[@]}" "${roots[@]}" | LC_ALL=C sort -z | sha256sum)" ||
  full_checkout "cannot list the links roots of HEAD"
on_disk="$(cd "$tree" && find "${present[@]}" ! -type d -print0 | LC_ALL=C sort -z | sha256sum)" ||
  full_checkout "cannot list the links roots on disk"
[ "$committed" = "$on_disk" ] || full_checkout "the links roots on disk differ from HEAD"
echo "sparse checkout of $(git -C "$tree" rev-parse HEAD): ${#roots[@]} links roots"

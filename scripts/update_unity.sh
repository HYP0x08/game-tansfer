#!/bin/zsh
# Bring engines/unity up to a commit of the game-porter repository. That folder is an unchanged export of game-porter:
# fix Unity bugs there, commit them, and run this again.
#   zsh scripts/update_unity.sh <path of the game-porter checkout> [commit, default: HEAD]
# Only committed work is taken. game-porter is only read. engines/unity/tools/ (built helpers) stays.
set -eu
setopt pipefail
root=${0:A:h:h}
target=$root/engines/unity
record=$root/engines/unity.commit   # which commit engines/unity is
repo=${1:?usage: zsh scripts/update_unity.sh <game-porter checkout> [commit]}
git -C "$repo" cat-file -e HEAD:converter/gameport/convert.py 2> /dev/null \
  || { print -u2 "$repo is not a checkout of game-porter."; exit 1; }
new=$(git -C "$repo" rev-parse --verify "${2:-HEAD}^{commit}")
work=$(mktemp -d "${TMPDIR:-/tmp}/update-unity.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir "$work/new" "$work/old"
git -C "$repo" archive "$new" | tar -x -C "$work/new"
[[ -s $work/new/converter/gameport/convert.py ]] || { print -u2 "$new isn't a complete game-porter."; exit 1; }

if [[ -d $target ]]; then
  old=$(<"$record")
  git -C "$repo" archive "$old" | tar -x -C "$work/old"
  changes=$(diff -rq -x tools -x __pycache__ -x .DS_Store "$work/old" "$target" || true)
  if [[ -n $changes ]]; then
    print -u2 "engines/unity was changed here. Move these changes to game-porter first:\n$changes"
    exit 1
  fi
  (cd "$work/old" && find . -type f -print0) | (cd "$target" && xargs -0 rm -f)
  find "$target" -type d -empty -not -path "$target/tools*" -delete
fi
mkdir -p "$target"
cp -R "$work/new/" "$target/"
print -r -- "$new" > "$record"
print "engines/unity is now game-porter $new."
print "Next: zsh engines/unity/setup.sh, then the tests (docs/testing.md)."
if [[ -n $(git -C "$repo" status --porcelain) ]]; then
  print "Note: $repo has uncommitted changes. They are not included."
fi

#!/usr/bin/env bash
# Puts tasks/offer-start-date together: the public project's own LifePack example as it is, and
# beside it the files this runner needs (added/). README.md here says what each part is.
#
#     demo/offer-start-date/assemble.sh             # the package from the public repository, at the commit below
#     demo/offer-start-date/assemble.sh PACKAGE     # or from a checkout of it: .../lifepacks/offer-start-date
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
target="$repo/tasks/offer-start-date"
upstream="https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam"
commit="b4c340d3981a0d0cf21ed8fef99ab320f659c07c"  # main, after the pull request that added the example
path="lifepacks/offer-start-date/tasks/offer-start-date"

[ ! -e "$target" ] || { echo "tasks/offer-start-date is there already: remove it to assemble the task again" >&2; exit 1; }

if [ $# -ge 1 ]; then
  [ -d "$1" ] || { echo "$1 is not a folder" >&2; exit 1; }
  package="$(cd "$1" && pwd)"
  [ ! -d "$package/tasks/offer-start-date" ] || package="$package/tasks/offer-start-date"
  from="$1"
else
  fetched="$(mktemp -d)"
  trap 'rm -rf "${fetched:?}"' EXIT
  git -C "$fetched" init -q
  git -C "$fetched" fetch -q --depth 1 "$upstream" "$commit"
  git -C "$fetched" checkout -q FETCH_HEAD -- "$path"
  package="$fetched/$path"
  from="$upstream at ${commit:0:7}"
fi
for needed in instruction.md context/permissions.yaml environment/workspace/meta.json tests/test_outcomes.cjs tests/rules.json; do
  [ -e "$package/$needed" ] || { echo "$package has no $needed: is it the task of lifepacks/offer-start-date?" >&2; exit 1; }
done

mkdir -p "$target"
cp -R "$here/added/." "$target/"
# The package's own files, unchanged.
cp "$package/instruction.md" "$target/"
cp -R "$package/environment/workspace" "$target/environment/"
cp "$package/context/permissions.yaml" "$target/context/"
cp "$package/tests/test_outcomes.cjs" "$package/tests/rules.json" "$target/tests/"

echo "tasks/offer-start-date: the package from $from, with $(find "$here/added" -type f | wc -l | tr -d ' ') files of this runner beside it"
echo "next:  runner/pale-run check tasks/offer-start-date --all"

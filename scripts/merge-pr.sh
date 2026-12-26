#!/usr/bin/env bash
# The API guards the PR head. The base can still advance after the fetch.
export GIT_NO_REPLACE_OBJECTS=1
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "Usage: merge-pr.sh <pull request number> <reviewed commit, full sha>" >&2
  exit 2
fi
pr="$1"
reviewed="$2"
if ! [[ "$pr" =~ ^[1-9][0-9]*$ ]]; then
  echo "  ✗ give the pull request as its number, not ${pr}" >&2
  exit 2
fi
hooks="$(cd "$(dirname "$0")" && pwd)/git-hooks"


# A name such as HEAD or a branch would resolve to whatever is there now,
# which is what this exists to tell apart from what was reviewed.
if ! [[ "$reviewed" =~ ^[0-9a-f]{40}$ ]]; then
  echo "  ✗ give the reviewed commit as its full 40-character sha, not ${reviewed}" >&2
  exit 2
fi

# Named outright so the pull request read and the merge are of the same
# repository as the origin/main fetched, whatever gh's default is.
origin_url="$(git config --get remote.origin.url)"
repo="$(sed -E 's#^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)##; s#/+$##; s#\.git$##' <<<"$origin_url")"
if [[ ${repo,,} != gtferguson/cade ]]; then
  echo "  ✗ expected origin to be GTFerguson/cade" >&2
  exit 1
fi

# Read from the fetch itself: a clone whose refspec does not cover main
# would leave origin/main where it was.
git fetch --quiet origin refs/heads/main
main="$(git rev-parse FETCH_HEAD)"
if ! git cat-file -e "${reviewed}^{commit}" 2>/dev/null; then
  echo "  ✗ ${reviewed} is not a commit in this checkout (fetch the branch first)" >&2
  exit 1
fi

pr_json="$(gh pr view "$pr" --jq '@json' --repo "$repo" --json state,baseRefName,headRefOid,title,url,labels,isDraft)"
# Include every page. A later request for changes must not disappear behind
# a page boundary or be overridden by a stranger posting a clean heading.
posts="$(gh api --paginate --jq '.[] | @json' "repos/$repo/issues/$pr/comments?per_page=100")"
reviews="$(gh api --paginate --jq '.[] | @json' "repos/$repo/pulls/$pr/reviews?per_page=100")"
fields="$(REVIEWED="$reviewed" python3 -c '
import json, os, re, sys
pr = json.loads(sys.stdin.readline())
reviewed = os.environ["REVIEWED"]
head = pr["headRefOid"]
held = pr["isDraft"] or any(label["name"].lower() == "hold" for label in pr["labels"])
# Any first line that reads as a round heading counts as a round, however
# it is written, so a round that blocks cannot be missed for a stray capital
# or full stop; only the exact clean form counts as clean. Rounds posted as
# reviews count as well as comments, in the order they were posted.
clean_form = re.compile(r"## Review round \d+ at `([0-9a-f]{40})`: clean round\s*")
round_like = re.compile(r"(?=[#*_\-\s]*[#*_])[#*_\-\s]*review\s+round\b", re.I)
named = re.compile(r"\b([0-9a-fA-F]{7,40})\b")
posts = []
for line in sys.stdin:
    if not line.strip():
        continue
    post = json.loads(line)
    if (post.get("user") or {}).get("login", "").lower() == "gtferguson":
        body = (post["body"] or "").strip()
        first = body.split("\n", 1)[0].strip()
        posts.append((post.get("submitted_at") or post.get("created_at") or "", not clean_form.fullmatch(first), first))
# Stands for a commit no round named; it resolves to none, which is taken as
# the worst.
UNNAMED = "a-round-naming-no-commit"
verdicts, found_elsewhere = [], []
# On a tie a blocking round wins.
for _, blocked, first in sorted(posts):
    if not round_like.match(first):
        continue
    # One that names no commit cannot be told to be about another, so it
    # counts against this one.
    shas = [sha.lower() for sha in named.findall(first)]
    is_clean = not blocked
    if not shas or any(reviewed.startswith(sha) for sha in shas):
        verdicts.append(is_clean)
    if not is_clean:
        # Whatever else its heading names: a round that found something and
        # names another commit as well as this one, or names none that can be
        # read, may be about that other commit. A later clean round at the
        # reviewed commit answers for the reviewed commit only.
        found_elsewhere += [sha for sha in shas if not reviewed.startswith(sha)] or (
            [] if shas else [UNNAMED])
clean = bool(verdicts) and verdicts[-1]
# The commits other than the reviewed one at which a round found something,
# whenever it was posted. Which of them matter is for git to say, below: one
# in the reviewed commit'"'"'s own history was answered by the rounds that led to
# the clean one, any other was not.
elsewhere = " ".join(dict.fromkeys(found_elsewhere))
for value in (pr["state"], pr["baseRefName"], head, held, clean, pr["url"], pr["title"], elsewhere):
    print(str(value).lower() if isinstance(value, bool) else str(value).replace("\n", " "))
' <<<"$pr_json
$posts
$reviews")"
# An answer that cannot be read stops the script above, under set -e, before
# anything is merged.
mapfile -t field <<<"$fields"
state="${field[0]}" base="${field[1]}" head="${field[2]}" held="${field[3]}"
clean="${field[4]}" url="${field[5]}" title="${field[6]}" found_elsewhere="${field[7]:-}"
commit_title="${title} (#${pr})"
failed=0
refuse() { echo "  ✗ $1" >&2; failed=1; }

# One folder for everything this run writes, cleared however the run ends.
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
# A replace ref in this checkout would show a commit as holding other files
# than it does: what the head and the reviewed commit hold is read as stored.
export GIT_NO_REPLACE_OBJECTS=1

# Whether the head is the reviewed commit with main taken in and nothing more.
# git is asked to merge the two itself: a conflict fails it, and anything a
# person changed on the way (a conflict settled, an edit in the merge, a later
# commit that changes a file) makes the head's files differ from what git made.
# Sets `unasked` when git could not be asked at all.
unasked=""
only_main_taken_in() {
  git cat-file -e "${head}^{commit}" 2>/dev/null || return 1
  git merge-base --is-ancestor "$reviewed" "$head" || return 1
  # What counts as a conflict must be git's own answer, not this machine's. A
  # merge driver (merge=union joins both sides and reports no conflict) can
  # be set for a path in the checkout's config, its private attributes, a
  # file core.attributesFile names, the user's or the system's own, the
  # environment, or a template git copies into a new repository, and the
  # list is git's to lengthen. So nothing is shut out by name. The merge is
  # made in an empty repository of its own that borrows this one's objects,
  # by a git started with an environment that holds only what is written
  # here: no setting, attribute or variable of this machine reaches it.
  local objects answer status made
  objects="$(git rev-parse --path-format=absolute --git-path objects)"
  # With no HOME and no XDG_CONFIG_HOME there is no user's config or
  # attributes file to find. The system's own are switched off by name; that
  # pair cannot be tried without writing to /etc. What the git installed here
  # itself brings (its template for a new repository) is trusted as git is.
  bare_git() {
    env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 \
      GIT_ALTERNATE_OBJECT_DIRECTORIES="$objects" git "$@"
  }
  status=0
  bare_git init --quiet --bare "$scratch/merge.git" >"$scratch/said" 2>&1 || status=$?
  if [ "$status" -eq 0 ]; then
    # Its answer and what it says besides are kept apart: a setting that
    # makes git talk must not be read as the tree it made.
    answer="$(bare_git --git-dir="$scratch/merge.git" \
                merge-tree --write-tree "$reviewed" "$main" 2>"$scratch/said")" || status=$?
  fi
  # git's exit status is asked for by itself: 1 is a conflict, for which it
  # still prints a tree, the one holding its markers.
  if [ "$status" -eq 1 ]; then
    return 1
  elif [ "$status" -ne 0 ]; then
    unasked="$(tr '\n' ' ' <"$scratch/said")"
    return 1
  fi
  made="${answer%%$'\n'*}"
  [ -n "$made" ] && [ "$made" = "$(git rev-parse "${head}^{tree}")" ]
}

# Whether a round found something at a commit that is not part of the
# reviewed commit's own history: the merged head, an earlier merged head, or
# one this checkout cannot place, which is taken as the worst.
unanswered_finding() {
  local sha commit
  for sha in $found_elsewhere; do
    commit="$(git rev-parse --verify --quiet "${sha}^{commit}" 2>/dev/null)" || { echo "$sha"; return 0; }
    if [ "$commit" = "$reviewed" ] || ! git merge-base --is-ancestor "$commit" "$reviewed"; then
      echo "$sha"
      return 0
    fi
  done
  return 1
}

echo "==> #${pr}: ${title}"
[ "$state" = "OPEN" ] || refuse "#${pr} is ${state}, not open"
[ "$base" = "main" ] || refuse "#${pr} is against ${base}, not main"
[ "$held" = "false" ] || refuse "#${pr} is a draft or on hold"
[ "$clean" = "true" ] \
  || refuse "the latest review round on #${pr} at ${reviewed:0:7} does not record it clean"
if [ "$head" = "$reviewed" ]; then
  holds="$reviewed"
elif git cat-file -e "${head}^{commit}" 2>/dev/null && ! git merge-base --is-ancestor "$main" "$head"; then
  # Said for what it is: taking main in again is all it needs
  holds="$head"
elif only_main_taken_in; then
  holds="$head"
  if at="$(unanswered_finding)"; then
    refuse "a review round on #${pr} at ${at:0:7} does not record it clean, and that commit is not part of the reviewed ${reviewed:0:7}: what it found needs a clean round at the head ${head:0:7}"
  fi
elif [ -n "$unasked" ]; then
  holds=""
  refuse "git could not be asked to merge ${reviewed:0:7} with main, so #${pr}'s head ${head:0:7} needs a round of its own. git said: ${unasked:-nothing}(a git older than 2.38 cannot make this merge, and a shallow clone lacks the history for it)"
else
  holds=""
  refuse "#${pr}'s head is ${head:0:7}, not the reviewed ${reviewed:0:7} and not that commit with main taken in cleanly: what was pushed after the clean round needs a round of its own"
fi
if [ -n "$holds" ] && ! git merge-base --is-ancestor "$main" "$holds"; then
  if [ "$holds" = "$reviewed" ]; then
    refuse "${holds:0:7} does not hold origin/main (${main:0:7}): merge main into the branch and run the check; if git makes the merge with no conflict it needs no new round, and this is run again with the same reviewed commit"
  else
    # The head is already past the reviewed commit, and what it added has
    # not been looked at here: only once it holds main can that be told.
    refuse "#${pr}'s head ${holds:0:7} does not hold origin/main (${main:0:7}): merge main into the branch and run the check, then run this again; whether it then needs a round depends on what else the head holds beyond the reviewed ${reviewed:0:7}"
  fi
fi
title_file="$scratch/title"
printf '%s\n' "$commit_title" >"$title_file"
SQUASH_TITLE=1 "${hooks}/commit-msg" "$title_file" >/dev/null 2>&1 \
  || refuse "#${pr}'s title would not pass the commit-msg hook as main's commit: ${title}"

if [ "$failed" -ne 0 ]; then
  echo "Not merged." >&2
  exit 1
fi

merged="$(gh api -X PUT "repos/${repo}/pulls/${pr}/merge" \
  -f merge_method=squash -f sha="$head" \
  -f commit_title="$commit_title" -f commit_message="$url" --jq 'select(.merged == true) | .sha')"
[[ $merged =~ ^[0-9a-f]{40}$ ]] || { echo "Merge unconfirmed" >&2; exit 1; }
echo "Merged #$pr at $head as $merged."

#!/bin/bash
# Move the family site's checkout to a commit and say whether it needs a restart.
#
#   scripts/deploy-site.sh [COMMIT] [--restart] [--dry-run]
#   scripts/deploy-site.sh --auto        (from a timer: put what was merged live)
#
# COMMIT defaults to origin/main. The site serves from a git worktree: its page
# files (static/) are read from disk on every request, so they are live as soon as
# the checkout moves; Python code is loaded once, so a commit that changes any .py
# file needs the service restarted. The script
#   1. fetches, and lists what would change (page files / server code);
#   2. copies site.db first (python -m homevideo.site backup, local folder);
#   3. checks the commit out (detached), unless a restart is needed and --restart
#      was not given: then it changes nothing and prints the one line to run,
#      because new page code may call routes the running server does not have;
#   4. with --restart, restarts the LaunchAgent and waits until /api/version says
#      the new commit is running;
#   5. prints how to go back.
# A restart an earlier run still owes (the checkout moved, the site still runs the
# code from before) is noticed from /api/version and treated the same way: held
# without --restart, done with it.
# It never edits the LaunchAgent's plist: a changed plist needs
# `launchctl bootout` + `bootstrap`, not a restart.
#
# --auto is --restart for a timer (a LaunchAgent every few minutes), so merging
# to main is the last step. It says nothing when there is nothing to do, and:
#   - one run at a time (a lock in SITE_STATE);
#   - waits while a pipeline job runs (`python -m homevideo...` other than
#     `serve`, `make-streams`, `describe ask` and `importer run`, the `homevideo`
#     command, or what SITE_BUSY matches): they run from the same checkout.
#     (make-streams and describe ask work for hours and the importer always runs;
#     they have all their code loaded when they start: nobody waits for them);
#   - with `gh` signed in, waits for the commit's GitHub checks and never deploys
#     a commit whose checks failed (SITE_CHECKS=off skips this, SITE_CHECKS=gh
#     makes it required);
#   - when the restarted site does not report the new commit, goes back to the
#     commit it ran before, restarts that, and skips the failed commit from then on
#     (a newer commit is tried as usual).
#
# Settings come from the environment, or from the home server's settings file
# (HOME_SERVER_ENV, default ~/home-server/home-server.env; the older
# ~/family-site/deploy.env is read when that file is missing):
#   SITE_WORKTREE  the checkout the site serves from      (required)
#   SITE_URL       where it answers on this machine       (default http://127.0.0.1:8790)
#   SITE_LABEL     the LaunchAgent's label                (needed for --restart)
#   SITE_DB        site.db, copied before the move        (optional)
#   SITE_BACKUPS   folder for that copy; it must exist    (needed with SITE_DB)
#   SITE_STATE     --auto's lock and skipped commit       (default ~/.cache/homevideo-deploy)
#   SITE_CHECKS    --auto: auto (gh if there), gh, or off (default auto)
#   SITE_WAIT      seconds to wait for a restarted site   (default 60)
#   SITE_BUSY      --auto: more processes to wait for, a grep -E pattern (the jobs' scripts)
set -euo pipefail

settings="${HOME_SERVER_ENV:-$HOME/home-server/home-server.env}"
[ -f "$settings" ] || settings="$HOME/family-site/deploy.env"
[ -f "$settings" ] && . "$settings"
target="origin/main"; restart=0; dry=0; auto=0
for arg in "$@"; do
  case "$arg" in
    --restart) restart=1 ;;
    --dry-run) dry=1 ;;
    --auto) auto=1; restart=1 ;;
    -h|--help) sed -n '2,48p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *) target="$arg" ;;
  esac
done
: "${SITE_WORKTREE:?set SITE_WORKTREE (or write it in ~/home-server/home-server.env)}"
SITE_URL="${SITE_URL:-http://127.0.0.1:8790}"
cd "$SITE_WORKTREE"

if [ "$auto" -eq 1 ]; then
  [ "$dry" -eq 0 ] || { echo "--auto and --dry-run don't go together" >&2; exit 2; }
  state="${SITE_STATE:-$HOME/.cache/homevideo-deploy}"
  mkdir -p "$state"
  # One run at a time; a lock left by a run that died more than an hour ago is old.
  if ! mkdir "$state/lock" 2>/dev/null; then
    if [ -n "$(find "$state/lock" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then
      rmdir "$state/lock" && mkdir "$state/lock"
    else
      exit 0
    fi
  fi
  trap 'rmdir "$state/lock" 2>/dev/null || true' EXIT
  say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "the checkout has local changes; not touching it:" >&2
  git status --short --untracked-files=no >&2
  exit 1
fi
git fetch --quiet origin
old="$(git rev-parse HEAD)"
new="$(git rev-parse --verify "$target^{commit}")"

# Server files (anything under src but the page files, or pyproject.toml) that
# differ between two commits: a commit that changes one needs a restart.
server_files() {
  git diff --name-only "$1" "$2" -- src pyproject.toml \
    | grep -v '^src/homevideo/site/static/' | grep -c . || true
}
# The commit the running site was started on ("" when it does not answer).
running_commit() {
  curl -fsS --max-time 5 "$SITE_URL/api/version" 2>/dev/null \
    | sed -n 's/.*"running": *"\([0-9a-f]*\)".*/\1/p' || true
}
line="launchctl kickstart -k gui/$(id -u)/${SITE_LABEL:-<the LaunchAgent label>}"

# What the site runs can be older than the checkout: an earlier deploy that moved
# the checkout and never got to its restart. That restart is still owed.
live="$(running_commit)"
owed=0
if [ -n "$live" ] && [ "$live" != "$new" ] && git cat-file -e "$live^{commit}" 2>/dev/null; then
  owed="$(server_files "$live" "$new")"
fi

# --auto's gates, for a new commit or a restart still owed alike.
if [ "$auto" -eq 1 ] && { [ "$old" != "$new" ] || [ "$owed" -gt 0 ]; }; then
  short="$(git rev-parse --short "$new")"
  # A commit that failed here before stays skipped; a newer one is tried.
  [ "$(cat "$state/skip" 2>/dev/null || true)" = "$new" ] && exit 0
  # A pipeline job runs from this checkout: not under its feet.
  # (Started as `python -m homevideo...` or as the `homevideo` command; and
  # whatever SITE_BUSY matches too, such as the scripts that run them.)
  busy='-m homevideo([. ]|$)|/bin/homevideo( |$)'
  [ -z "${SITE_BUSY:-}" ] || busy="$busy|$SITE_BUSY"
  job="$(ps -axo command= | grep -E -- "$busy" | grep -v -E -- '-m homevideo\.(site (serve|make-streams)|describe ask|importer run)( |$)' \
    | grep -v -e grep -e deploy-site | head -1 || true)"
  if [ -n "$job" ]; then
    say "$short waits: a job is running ($job)"
    exit 0
  fi
  checks="${SITE_CHECKS:-auto}"
  if [ "$checks" = "auto" ]; then
    if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then checks=gh; else checks=off; fi
  fi
  if [ "$checks" = "gh" ]; then
    slug="$(git remote get-url origin | sed -E 's#(\.git)?/*$##; s#^.*[:/]([^/]+/[^/]+)$#\1#')"
    runs="$(gh api "repos/$slug/commits/$new/check-runs?per_page=100" \
      --jq '.check_runs[] | "\(.status) \(.conclusion) \(.name)"' 2>/dev/null)" || {
      say "$short waits: could not read its GitHub checks"; exit 0; }
    if [ -z "$runs" ] || printf '%s\n' "$runs" | grep -qv '^completed '; then
      exit 0                                     # (checks not finished yet)
    fi
    bad="$(printf '%s\n' "$runs" | grep -v -E '^completed (success|skipped|neutral) ' || true)"
    if [ -n "$bad" ]; then
      say "$short not deployed: its checks did not pass:"
      printf '%s\n' "$bad" | sed 's/^/    /'
      echo "$new" > "$state/skip"
      exit 0
    fi
  fi
  say "deploying $short"
fi

if [ "$old" = "$new" ] && [ "$owed" -eq 0 ]; then
  [ "$auto" -eq 0 ] || exit 0
  echo "already on $(git rev-parse --short HEAD); nothing to do"
  [ -n "$live" ] || echo "  (the site did not answer at $SITE_URL, so what it runs was not checked)"
  exit 0
fi

page=0; code=0
if [ "$old" != "$new" ]; then
  changed="$(git diff --name-only "$old" "$new" -- src pyproject.toml)"
  page="$(printf '%s\n' "$changed" | grep -c '^src/homevideo/site/static/' || true)"
  code="$(server_files "$old" "$new")"
  echo "from $(git rev-parse --short "$old") to $(git rev-parse --short "$new"): $(git rev-list --count "$old..$new") commits"
  echo "  page files changed: $page   server files changed: $code"
  # (sed reads the list to its end: head would close it early, and pipefail end this script.)
  git log --oneline --no-decorate "$old..$new" | sed -n '1,40s/^/    /p'
fi
if [ "$owed" -gt 0 ]; then
  echo "the site still runs $(git rev-parse --short "$live"): $owed server files differ from $(git rev-parse --short "$new")"
fi
need=$((code + owed))

if [ "$need" -gt 0 ] && [ "$restart" -eq 0 ]; then
  echo
  if [ "$old" = "$new" ]; then
    echo "The checkout is already there, but the restart is still owed. Run this again"
    echo "with --restart, or restart by hand:"
    echo "  $line"
  else
    echo "This needs a restart, so nothing was changed. Run it again with --restart,"
    echo "or check the commit out and restart by hand:"
    echo "  cd $SITE_WORKTREE && git checkout --detach $new && $line"
  fi
  exit 3
fi
if [ "$dry" -eq 1 ]; then
  echo "dry run: nothing changed"
  exit 0
fi
# (Asked for before anything moves: a checkout without its restart is the state
# this script exists to avoid.)
[ "$need" -eq 0 ] || : "${SITE_LABEL:?set SITE_LABEL to restart the site}"

if [ "$old" != "$new" ]; then
  if [ -n "${SITE_DB:-}" ]; then
    : "${SITE_BACKUPS:?set SITE_BACKUPS to copy SITE_DB before deploying}"
    PYTHONPATH="$SITE_WORKTREE/src" "${SITE_PYTHON:-python3}" -m homevideo.site backup \
      --db "$SITE_DB" --dest "$SITE_BACKUPS" | sed 's/^/  /'
  fi
  git checkout --quiet --detach "$new"
  echo "checked out $(git rev-parse --short HEAD)"
fi

back="$old"
[ "$owed" -gt 0 ] && back="$live"        # (what the site ran before this)
if [ "$need" -gt 0 ]; then
  # (A restart command that fails is a site that does not come up: the wait
  # below runs out and says so, and --auto goes back.)
  launchctl kickstart -k "gui/$(id -u)/$SITE_LABEL" || echo "the restart command failed" >&2
  running=""
  for _ in $(seq 1 $(( ${SITE_WAIT:-60} / 2 ))); do
    sleep 2
    running="$(running_commit)"
    [ "$running" = "$new" ] && break
  done
  if [ "$running" != "$new" ]; then
    echo "the site does not report $new after ${SITE_WAIT:-60} s (it says: ${running:-nothing})." >&2
    if [ "$auto" -eq 1 ]; then
      # Back to what ran before, and this commit is not tried again.
      echo "$new" > "$state/skip"
      git checkout --quiet --detach "$back"
      launchctl kickstart -k "gui/$(id -u)/$SITE_LABEL" || echo "the restart command failed" >&2
      for _ in $(seq 1 $(( ${SITE_WAIT:-60} / 2 ))); do
        sleep 2
        running="$(running_commit)"
        [ "$running" = "$back" ] && break
      done
      if [ "$running" = "$back" ]; then
        say "went back: the site runs $(git rev-parse --short "$back") again; $(git rev-parse --short "$new") is skipped" >&2
      else
        say "went back to $(git rev-parse --short "$back"), but the site does not report it either (it says: ${running:-nothing})" >&2
      fi
      exit 1
    fi
    echo "to go back: cd $SITE_WORKTREE && git checkout --detach $back && $line" >&2
    exit 1
  fi
  echo "restarted; the site is running $(git rev-parse --short "$new")"
else
  echo "page files only: live now, no restart. Open tabs offer a Reload."
fi
echo "to go back: cd $SITE_WORKTREE && git checkout --detach $(git rev-parse --short "$back")$([ "$need" -gt 0 ] && echo " && $line")"

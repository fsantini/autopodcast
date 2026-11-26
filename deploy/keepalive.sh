#!/usr/bin/env bash
# Keep the NotebookLM login alive between the weekly runs (cron, every 20 minutes - the interval notebooklm-py recommends).
#   keepalive.sh                                   default data dir (data/ in the project)
#   PODCAST_DATA_DIR=/my/data/dir keepalive.sh     another podcast; one line per data dir that has its own login
# The login folder is <data dir>/notebooklm/ if it exists, else ~/.notebooklm (see common.sh).
# Silent while everything works. On the first failure it writes to <data dir>/logs/keepalive.log and to stderr (cron
# mails that); further failures are only logged, so an expired login does not send a mail every 20 minutes.
# Recovery is logged once. If it keeps failing, log in again (the message says how).
set -u
. "$(dirname "$(readlink -f "$0")")/common.sh"

LOGDIR="$DATA/logs"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/keepalive.log"
MARK="$LOGDIR/.keepalive_failing"

out="$(timeout 120 "$ROOT/venv3.13/bin/notebooklm" auth refresh --quiet --verify 2>&1)"
code=$?

if [ "$code" -eq 0 ]; then
  if [ -e "$MARK" ]; then
    rm -f "$MARK"
    echo "$(date '+%F %T') keepalive recovered" >>"$LOG"
  fi
  exit 0
fi

msg="$(date '+%F %T') NotebookLM keepalive failed for $NOTEBOOKLM_LOGIN (exit $code): $out"
echo "$msg" >>"$LOG"
if [ ! -e "$MARK" ]; then
  touch "$MARK"
  echo "$msg" >&2
  echo "If this persists, run: NOTEBOOKLM_HOME=$NOTEBOOKLM_LOGIN $ROOT/venv3.13/bin/notebooklm login" >&2
fi
exit "$code"

#!/usr/bin/env bash
# Run the pipeline for ONE topic and publish the episode. Meant for cron.
#   run_topic.sh "MSK MRI"                          full run, uploads to the site
#   run_topic.sh "MSK MRI" --until screen --no-state   safe dry run (extra arguments go to `podcast run`)
#   PODCAST_DATA_DIR=/my/data/dir run_topic.sh "Topic"   another podcast (its own config, secrets, state)
#
# - the data dir (default: data/ in the project) holds config.yaml, secrets.yaml/.env, music, state and logs, and
#   optionally notebooklm/, the NotebookLM login folder (else ~/.notebooklm; see common.sh)
# - one run at a time (lock), so a long run can never overlap with the next one
# - everything goes to <data dir>/logs/podcast-YYYY-MM.log; failures are also appended to <data dir>/logs/failures.log
#   and printed on stderr, which cron mails to MAILTO / the local user when mail is set up
# - the lock is shared by ALL podcasts of this installation (simplest safe choice, also when they share a login)
# - a run that hangs is stopped after PODCAST_TIMEOUT (default 4h) so it cannot hold the lock forever
# Exit code: the pipeline's (0 ok, 1 a topic or upload failed), 75 = skipped because another run was active.
set -u

. "$(dirname "$(readlink -f "$0")")/common.sh"
cd "$ROOT" || exit 2
TOPIC="${1:?usage: run_topic.sh \"TOPIC NAME\" [extra podcast-run arguments]}"
shift

export PYTHONUNBUFFERED=1

LOGDIR="$DATA/logs"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/podcast-$(date +%Y-%m).log"

code=0
{
  echo "=== $(date '+%F %T %Z') start: $TOPIC (data dir $DATA, NotebookLM login $NOTEBOOKLM_LOGIN)"
  exec 9>"$ROOT/.podcast.lock"
  if ! flock -n 9; then
    echo "SKIPPED: another pipeline run is still active"
    code=75
  else
    timeout --signal=TERM --kill-after=60 "${PODCAST_TIMEOUT:-4h}" \
      "$ROOT/venv3.13/bin/podcast" --data-dir "$DATA" run --topic "$TOPIC" --publish "$@"
    code=$?
    [ "$code" -eq 124 ] && echo "TIMEOUT: stopped after ${PODCAST_TIMEOUT:-4h}"
  fi
  echo "=== $(date '+%F %T %Z') end: $TOPIC (exit $code)"
} >>"$LOG" 2>&1

if [ "$code" -ne 0 ]; then
  msg="$(date '+%F %T') podcast run for \"$TOPIC\" ended with exit code $code - see $LOG"
  echo "$msg" >>"$LOGDIR/failures.log"
  echo "$msg" >&2
fi

find "$LOGDIR" -name 'podcast-*.log' -mtime +120 -delete 2>/dev/null
exit "$code"

# Shared setup for the cron scripts (sourced, not run). Both scripts follow the same convention:
#   PODCAST_DATA_DIR=/my/data/dir run_topic.sh "Topic"
#   PODCAST_DATA_DIR=/my/data/dir keepalive.sh
# Sets ROOT (project), DATA (absolute data dir, default data/ in the project) and the cron environment.
# If DATA contains a notebooklm/ folder it becomes the NotebookLM login folder (NOTEBOOKLM_HOME), unless
# NOTEBOOKLM_HOME is already set; otherwise the library's default ~/.notebooklm is used.

ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# a relative PODCAST_DATA_DIR is relative to the folder the script was started from (resolved before any cd)
DATA="$(realpath -m "${PODCAST_DATA_DIR:-$ROOT/data}")"
if [ ! -d "$DATA" ]; then
  echo "$(basename "$0"): data dir $DATA does not exist (check PODCAST_DATA_DIR)" >&2
  exit 2
fi

# cron starts with a minimal environment
export PATH="/usr/local/bin:/usr/bin:/bin"
export HOME="${HOME:-$(getent passwd "$(id -un)" | cut -d: -f6)}"
export LC_ALL="${LC_ALL:-C.UTF-8}"

if [ -z "${NOTEBOOKLM_HOME:-}" ] && [ -d "$DATA/notebooklm" ]; then
  export NOTEBOOKLM_HOME="$DATA/notebooklm"
fi
NOTEBOOKLM_LOGIN="${NOTEBOOKLM_HOME:-$HOME/.notebooklm}"  # for messages only

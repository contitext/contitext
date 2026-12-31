#!/bin/sh
# Reminds an agent to read the project's context when it starts, and to record when it has
# worked for a while without doing so. Claude Code and Codex run it: contitext.sh start|tool|stop,
# with the event as JSON on standard input.
#
# It sends nothing anywhere and does not read the conversation. All it keeps, in the plugin's
# own data folder, is per session: whether a project is selected, and since when there is work
# that was not recorded.
#
# CONTITEXT_REMIND_MINUTES: how long to wait before the reminder (default 15; 0 turns it off).
set -eu
umask 077
event=$(cat)
# The first match is the event's own field: quotes inside its texts are escaped.
field() { printf '%s' "$event" | grep -o "\"$1\" *: *\"[^\"]*\"" | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/'; }
is_true() { printf '%s' "$event" | grep -q "\"$1\" *: *true"; }
failed() { is_true isError; }

session=$(field session_id | tr -cd 'A-Za-z0-9_-')
[ -n "$session" ] || exit 0
folder=${CLAUDE_PLUGIN_DATA:?}/sessions
project=$folder/$session.project
work=$folder/$session.work
mkdir -p "$folder"

case $1 in
start)
  find "$folder" -type f -mtime +7 -exec rm -f {} +
  cat <<'TEXT'
Contitext keeps the shared context of a project across agents and conversations. If a project is selected for this folder, project_status (a tool of the Contitext MCP server) returns its latest handoff; read it before the first piece of work here. A decision by the user or a question left open is recorded there when it comes up (context_record), also in a short conversation. If no project is selected, go on without it. If the Contitext tools are missing or fail, say so to the user in one line: nothing is being read or recorded then.
TEXT
  ;;
tool)
  case $(field tool_name) in
  *__project_status)
    # The first "bound" is the answer; its texts may hold others.
    case $(printf '%s' "$event" | grep -o 'bound\\*" *: *[a-z]*' | head -n 1) in
    *true) : >"$project" ;;
    *false) rm -f "$project" ;;
    esac
    ;;
  *__project_use) failed || : >"$project" ;;
  *__context_record | *__context_handoff | *__context_replace)
    if ! failed; then
      : >"$project"
      rm -f "$work"
    fi
    ;;
  *) [ -e "$work" ] || date +%s >"$work" ;;
  esac
  ;;
stop)
  # A script that runs Claude Code reads its last message: that must stay the answer.
  case ${CLAUDE_CODE_ENTRYPOINT:-} in sdk-*) exit 0 ;; esac
  minutes=${CONTITEXT_REMIND_MINUTES:-15}
  case $minutes in '' | *[!0-9]*) echo "CONTITEXT_REMIND_MINUTES must be a number of minutes" >&2; exit 1 ;; esac
  [ "$minutes" -gt 0 ] && [ -e "$project" ] && [ -e "$work" ] || exit 0
  # Already going on because of a reminder: never remind twice in a row.
  if is_true stop_hook_active; then exit 0; fi
  [ $(($(date +%s) - $(cat "$work"))) -ge $((minutes * 60)) ] || exit 0
  rm -f "$work" # the next work starts the clock again
  cat <<'JSON'
{"decision": "block", "reason": "Contitext reminder: there was work in this folder for a while, and nothing of it was recorded in the project. If the next agent needs to know something from it, call context_handoff now (or context_record for a single decision or open question), then end with one short line that says what was saved. A small change that the files show by themselves, such as a corrected typo, is not worth an entry: then only say that nothing needed to be saved. If saving fails, tell the user that it is not saved. Do not do any other work."}
JSON
  ;;
esac

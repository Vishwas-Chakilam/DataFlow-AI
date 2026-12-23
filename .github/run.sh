#!/bin/bash
# run.sh COMMAND... : run a command and, if it fails, show failed checks and its last lines on the summary page of the run
log=$(mktemp)
"$@" 2>&1 | tee "$log"
code=${PIPESTATUS[0]}
if [ "$code" -ne 0 ]; then
  text=$({ grep -E '^ *(FAIL|FAILED|ERROR) ' "$log" | head -n 20; echo; tail -n 30 "$log"; } | tr -d '\r' | cut -c1-300 | sed 's/%/%25/g' | awk 'NR > 1 {printf "%%0A"} {printf "%s", $0}')
  echo "::error title=Last lines of the output::$text"
fi
exit "$code"

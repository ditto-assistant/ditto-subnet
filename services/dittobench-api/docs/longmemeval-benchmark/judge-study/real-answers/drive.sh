#!/bin/bash
# Re-judge 1,000 real LME-S answers with Peyton's panel. Stops at the $ cap,
# measured from the OpenRouter key's own usage counter.
set -uo pipefail
cd ~/judge-recheck
CAP=${CAP:-15}
[ -n "${OPENROUTER_API_KEY:-}" ] || { echo "no OPENROUTER_API_KEY"; exit 1; }
usage() { curl -fsS https://openrouter.ai/api/v1/key -H "Authorization: Bearer $OPENROUTER_API_KEY" | python3 -c 'import json,sys;print(json.load(sys.stdin)["data"]["usage"])'; }
U0=$(usage); echo "usage0=$U0"
join() { local s=""; for m in "$@"; do s="$s;$m"; done; echo "${s#;}"; }
NR='{"reasoning":{"enabled":false}}'
BU='{"max_tokens":1024}'
P="openai/gpt-4o-2024-08-06 openai/gpt-6-luna openai/gpt-5.6-luna qwen/qwen3.8-flash deepseek/deepseek-v4.1-flash mistralai/mistral-large-4-0 moonshotai/kimi-k3 z-ai/glm-5.3-flash minimax/minimax-m3.1-flash"

run_phase() {
  python3 -I run_judges.py --probes real_answers.jsonl --refs longmemeval_oracle.json --out full.jsonl --models "$2" --reps 3 --workers 40 &
  local pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 30
    local spent
    spent=$(python3 -c "print(round($(usage)-$U0,3))")
    echo "[$1] spent=\$$spent"
    if python3 -c "import sys;sys.exit(0 if $spent>=$CAP else 1)"; then
      echo "CAP HIT"; kill "$pid"; wait "$pid"; return 1
    fi
  done
  wait "$pid"
}

A=()
for m in $P; do A+=("$m@official|$m|"); done
for m in $P; do
  case $m in z-ai/glm-5.3-flash|minimax/minimax-m3.1-flash) ;; *) A+=("$m@noreason|$m|$NR") ;; esac
done
run_phase "official+noreason" "$(join "${A[@]}")" || exit 0

B=()
for m in $P; do [ "$m" = mistralai/mistral-large-4-0 ] || B+=("$m@budget|$m|$BU"); done
run_phase "budget" "$(join "${B[@]}")" || exit 0
echo "ALL DONE spent=\$$(python3 -c "print(round($(usage)-$U0,3))")"

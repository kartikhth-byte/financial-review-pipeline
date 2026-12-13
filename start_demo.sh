#!/usr/bin/env bash
# ONE COMMAND to set up, run, verify and open the app on your own Mac or Linux machine (no GPU, no cloud).
#
#   bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml
#
# Safe to run again: anything already done is skipped. The second time, just run: bash start_demo.sh
set -uo pipefail
cd "$(dirname "$0")"; HERE=$PWD; REC=$HERE/runs/20261211T132534Z; OS=$(uname); EML=${1:-}
say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
stop() { printf '\n\033[31mSTOPPED:\033[0m %s\n' "$*"; exit 1; }

say "Step 1 of 6: checking the tools you installed"
if [[ $OS == Darwin ]]; then INSTALL="brew install git uv tesseract clamav postgresql@16"
else INSTALL="sudo apt install -y git tesseract-ocr clamav postgresql-16 postgresql-16-pgvector pipx && pipx install uv"; fi
miss=()
for x in git uv tesseract clamscan freshclam; do command -v $x >/dev/null || miss+=("$x"); done
if [[ -z ${PG_BIN:-} ]]; then
  if command -v pg_ctl >/dev/null; then PG_BIN=$(dirname "$(command -v pg_ctl)")
  elif [[ $OS == Darwin ]] && command -v brew >/dev/null && [[ -x "$(brew --prefix postgresql@16 2>/dev/null)/bin/pg_ctl" ]]; then PG_BIN=$(brew --prefix postgresql@16)/bin
  elif [[ -x /usr/lib/postgresql/16/bin/pg_ctl ]]; then PG_BIN=/usr/lib/postgresql/16/bin; fi
fi
[[ -n ${PG_BIN:-} && -x ${PG_BIN:-x}/pg_ctl ]] || miss+=("postgresql-16")
(( ${#miss[@]} == 0 )) || stop "missing: ${miss[*]}
Install them with this command, then run start_demo.sh again:
  $INSTALL"
export PG_BIN; echo "ok: $("$PG_BIN/pg_ctl" --version)"

say "Step 2 of 6: checking the pgvector database extension"
SHARE=$("$PG_BIN/pg_config" --sharedir 2>/dev/null || echo /usr/share/postgresql/16)
if [[ ! -f $SHARE/extension/vector.control ]]; then
  [[ $OS == Darwin ]] || stop "pgvector is not installed for Postgres 16. Run:  sudo apt install -y postgresql-16-pgvector   then run start_demo.sh again"
  echo "pgvector not found for this Postgres: building pgvector 0.8.0 from its official source (one time, about a minute)"
  rm -rf .build/pgvector; mkdir -p .build
  git clone -q --depth 1 --branch v0.8.0 https://github.com/pgvector/pgvector.git .build/pgvector || stop "could not download pgvector; check your internet connection"
  (cd .build/pgvector && make -s PG_CONFIG="$PG_BIN/pg_config" && make -s install PG_CONFIG="$PG_BIN/pg_config") || stop "pgvector build failed (see the messages above)"
fi
echo "ok: pgvector $(grep default_version "$SHARE/extension/vector.control" | cut -d"'" -f2)"

say "Step 3 of 6: checking the virus-scanner definitions"
printf 'test\n' > .clamtest
if ! clamscan --no-summary .clamtest >/dev/null 2>&1; then
  if [[ $OS == Darwin ]]; then
    C=$(brew --prefix)/etc/clamav
    [[ -f $C/freshclam.conf ]] || sed '/^Example/d' "$C/freshclam.conf.sample" > "$C/freshclam.conf"
    echo "downloading virus definitions (one time, a few minutes)"
    freshclam || { rm -f .clamtest; stop "could not download virus definitions; check your internet connection, then run start_demo.sh again"; }
  else rm -f .clamtest; stop "virus definitions are missing. Run:  sudo freshclam   then run start_demo.sh again"; fi
fi
rm -f .clamtest; echo "ok: $(clamscan --version)"

say "Step 4 of 6: setting up the Python environments (first time: a few minutes)"
if [[ -f local.env && -x .venvs/stagebc/bin/python && -x .venvs/tools/bin/python ]]; then echo "ok: already set up"
else bash setup_local.sh || stop "setup failed (see the messages above)"; fi
source local.env

say "Step 5 of 6: running the pipeline on the email and checking it matches the recorded run"
if [[ -f .demo_verified ]] && grep -q PASS .demo_verified; then echo "ok: already done ($(head -1 .demo_verified))"
else
  [[ -n $EML && -f $EML ]] || stop "tell me where the email file is, for example:
  bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml"
  bash run.sh "$EML" --cache "$REC" --no-answers || stop "the run stopped. Open runs/latest/EVIDENCE.md to see which stage and why."
  NEW=$(cd runs/latest && pwd -P)
  bash scripts/compare_runs.sh "$NEW" "$REC" || stop "your run does not match the recorded run (details above)."
  printf '%s\nPASS: reproduces the recorded run\n' "$(basename "$NEW")" > .demo_verified
fi

say "Step 6 of 6: starting the app"
if [[ -z ${ANTHROPIC_API_KEY:-} ]]; then
  echo "To ask your own questions, paste your Anthropic API key and press Enter. It is not saved anywhere."
  echo "To only browse the recorded answers and checks, just press Enter."
  read -r -s -p "API key: " ANTHROPIC_API_KEY; echo; export ANTHROPIC_API_KEY
fi
export ANSWER_BUDGET_USD=${ANSWER_BUDGET_USD:-5}
export UI_TOKEN=${UI_TOKEN:-$("$PY" -c 'import secrets; print(secrets.token_urlsafe(12))')}
URL="http://localhost:${UI_PORT:-8765}/?token=$UI_TOKEN"
echo
echo "The app opens in your browser in a few seconds. If it doesn't, copy this link into the browser:"
echo "  $URL"
echo "Keep this window open while you use the app. To stop it, click here and press Ctrl+C."
echo "Questions you ask cost about \$0.10 each, capped at \$$ANSWER_BUDGET_USD for this session."
( sleep 8; if [[ $OS == Darwin ]]; then open "$URL"; else xdg-open "$URL" >/dev/null 2>&1 || true; fi ) &
PIPELINE_RUN=$REC exec bash ui.sh

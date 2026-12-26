#!/bin/bash
# setup.sh: puts the runner in its place on this Mac, once. It starts no task and uses no AI.
# What is there already stays, so you can run it again at any time. It writes only here:
#   ~/arche/              your runs, the settings, a practice run, and input/ for the files that tasks may read
#   ~/.arche/             the runner's own Claude sign-in, in a file that only you can read
#   ~/.zshrc              one line: the short command arche-run (~/.bash_profile, if your shell is bash)
set -u
umask 077
HERE=$(cd "$(dirname "$0")" && pwd)
HOME_OF_RUNS=$HOME/arche
SIGNIN=$HOME/.arche/claude_token
PYTHON=/usr/bin/python3
"$PYTHON" -B -c '' >/dev/null 2>&1 || PYTHON=$(command -v python3)
case ${SHELL:-} in */bash) RC=$HOME/.bash_profile ;; *) RC=$HOME/.zshrc ;; esac
ALIAS="alias arche-run='$PYTHON -I -B \"$HERE/arche_run.py\"'"

say() { echo "$*" | fold -s -w 90 | sed 's/^/   /'; }
stop() {
    echo
    say "STOPPED: $*"
    say "What is done already stays. Run setup.sh again when this is solved."
    exit 1
}
ask() {
    echo
    printf '   %s ' "$1"
    IFS= read -r ANSWER || stop "no answer came."
}
keep() {  # keep <a file> <its place>: only where nothing is yet
    [ -e "$2" ] && return
    mkdir -p "$(dirname "$2")" && cp "$1" "$2.new" && mv "$2.new" "$2" || stop "$2 could not be written."
}

echo
echo "1 of 5. What this Mac has"
[ "$(uname)" = Darwin ] || stop "the runner needs macOS: its walls are the sandbox of macOS."
"$PYTHON" -B -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || stop "Python 3.9 or later is missing. This installs it: xcode-select --install"
for NAME in claude codex; do
    command -v "$NAME" >/dev/null || stop "the program '$NAME' is missing. Install it and sign in to it once: see README.md, 'Try it'."
    say "$NAME: $("$NAME" --version 2>/dev/null | head -1)"
done
TAKEN=$(grep -nE '^[[:space:]]*alias[[:space:]]+arche-run=' "$RC" 2>/dev/null | grep -vF "$ALIAS" | tail -1)
[ -z "$TAKEN" ] || stop "the command arche-run is taken: line ${TAKEN%%:*} of $RC gives it to another program, or to another copy of this one. If you no longer need that, take the line out."

echo
echo "2 of 5. The folder for your runs"
keep "$HERE/SETTINGS.json" "$HOME_OF_RUNS/SETTINGS.json"
keep "$HERE/CLOSED.txt" "$HOME_OF_RUNS/CLOSED.txt"
keep "$HERE/KINDS/CHECKED.tsv" "$HOME_OF_RUNS/KINDS/CHECKED.tsv"
keep "$HERE/examples/INPUT.md" "$HOME_OF_RUNS/input/README.md"
ls -d "$HOME_OF_RUNS"/*_practice >/dev/null 2>&1 ||
    keep "$HERE/examples/practice/TASKS.md" "$HOME_OF_RUNS/$(date +%Y%m%d)_practice/TASKS.md"
say "Your runs, the settings and a practice run are in ~/arche. Tasks may read only from ~/arche/input."

echo
echo "3 of 5. The short command"
if ! grep -qxF "$ALIAS" "$RC" 2>/dev/null; then
    printf '\n# the runner: one file of tasks, one command\n%s\n' "$ALIAS" >> "$RC" || stop "$RC could not be changed."
fi
say "From now on, every new Terminal window knows: arche-run"

echo
echo "4 of 5. The runner's own Claude sign-in"
ANSWER=new
if [ -s "$SIGNIN" ]; then
    ask "A sign-in is there already. Type keep to keep it, or new to make a new one:"
fi
if [ "$ANSWER" != keep ]; then
    say "Your browser opens. Sign in with the Claude account that the runner may use, and allow it."
    say "Then this window shows one long line that begins with sk-ant-oat. Copy that whole line."
    ask "Press Enter to begin."
    claude setup-token || stop "claude setup-token did not come to its end."
    stty sane
    echo
    say "Paste the long line here. Then press Enter two times."
    say "It stays invisible. Never paste it into a chat."
    trap 'stty echo' EXIT
    stty -echo
    TOKEN=
    while IFS= read -r MORE; do  # up to an empty line: the window may have cut the long line in two
        [ -z "$MORE" ] && [ -n "$TOKEN" ] && break
        TOKEN=$TOKEN$MORE
    done
    while IFS= read -r -t 1 MORE; do :; done  # nothing of it is left for the next question or the shell
    stty echo
    echo
    TOKEN=$(printf '%s' "$TOKEN" | tr -d '[:space:]')
    case $TOKEN in
        sk-ant-oat*[!A-Za-z0-9_-]*) stop "the pasted text holds signs that a sign-in line does not have. Nothing was saved." ;;
        sk-ant-oat*) [ ${#TOKEN} -ge 80 ] || stop "the pasted line is too short: ${#TOKEN} signs. Nothing was saved." ;;
        *) stop "the pasted text does not begin with sk-ant-oat. Nothing was saved." ;;
    esac
    mkdir -p "$(dirname "$SIGNIN")" && chmod 700 "$(dirname "$SIGNIN")" && printf '%s\n' "$TOKEN" > "$SIGNIN.new" &&
        chmod 600 "$SIGNIN.new" && mv "$SIGNIN.new" "$SIGNIN" || stop "the sign-in could not be saved."
    TOKEN=
    say "Saved. Only you can read it."
fi

echo
echo "5 of 5. The Codex account"
if grep -qF '"codex"' "$HOME_OF_RUNS/ACCOUNTS.json" 2>/dev/null; then
    say "You confirmed it already."
else
    WHO=$("$PYTHON" -I -B -c '
import base64, json, os, sys
lane = json.load(open(sys.argv[1]))["walls"]["lanes"]["codex"]
part = json.load(open(os.path.expanduser(lane["codex_home"]) + "/auth.json"))["tokens"]["id_token"].split(".")[1]
d = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
print(d.get("email") or d["https://api.openai.com/profile"]["email"],
      "(" + d.get("https://api.openai.com/auth", {}).get("chatgpt_plan_type", "plan not named") + ")")
' "$HOME_OF_RUNS/SETTINGS.json" 2>/dev/null)
    [ -n "$WHO" ] || stop "Codex has no ChatGPT sign-in yet. Type codex, sign in, and run setup.sh again."
    ask "Codex is signed in as $WHO. May the runner use it? Type yes or no:"
    if [ "$ANSWER" = yes ]; then
        "$PYTHON" -I -B "$HERE/arche_run.py" yes codex >/dev/null 2>&1
        grep -qF '"codex"' "$HOME_OF_RUNS/ACCOUNTS.json" 2>/dev/null || stop "the account was not recorded."
        say "Recorded: only a fingerprint of the account's number."
    else
        say "It stays out until you confirm it: arche-run yes codex"
    fi
fi

echo
echo "The setup is complete. Open a NEW Terminal window and type:"
echo
echo "   arche-run practice"
echo

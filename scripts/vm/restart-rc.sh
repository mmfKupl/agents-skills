#!/bin/bash
# Restart Remote Control and every chat in tmux claude-rc with memory reaping off,
# and send each chat one message to go on.
# Install: copy claude-rc to ~/bin and agent-projects-watch-memory.conf to
# ~/.config/systemd/user/agent-projects-watch.service.d/memory.conf, then
# systemctl --user daemon-reload && systemctl --user restart agent-projects-watch.
# The restart stops every command the chats run. With POKE=1 each chat gets a message to
# start again what was stopped; without it the chats come back idle and wait for the developer.
set -u
VAR="CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000"
CLAUDE=$HOME/.local/bin/claude
log=$HOME/tmp/restart-rc-$(date -u +%Y%m%d-%H%M).log
mkdir -p "$HOME/tmp"
exec > >(tee -a "$log") 2>&1

q() { printf "'%s'" "$(printf %s "$1" | sed "s/'/'\\\\''/g")"; }

poke="Remote Control on this VM was restarted at $(date -u +%H:%M) UTC with $VAR, so Claude Code no longer stops background commands when memory runs low. The restart stopped every command this chat had running, background ones too, such as runner jobs, a dev stand's docker compose, or e2e. The developer said: «перезапусти сразу. потом просто все чаты пни еще раз чтобы они продолжили». Continue from where you stopped: start again what the restart stopped, and finish the turn as your workflow says. A question you asked about starting again a job that Claude Code stopped for low memory is answered by this: start it again. If you were waiting for the developer's answer to another question, ask it again in one line and wait."

rows=$(tmux list-panes -s -t claude-rc -F "#{window_index}	#{pane_current_path}	#{pane_start_command}" | awk -F'\t' '$1!=0')
echo "$rows" > "$HOME/tmp/restart-rc-windows.txt"

sed -i "s|^cmd=\"\$HOME/.local/bin/claude remote-control|cmd=\"env $VAR \$HOME/.local/bin/claude remote-control|" "$HOME/bin/claude-rc"
grep -n '^cmd=' "$HOME/bin/claude-rc"

tmux kill-session -t claude-rc
sleep 5
"$HOME/bin/claude-rc" | tail -2

while IFS=$'\t' read -r index dir start; do
  [ -z "$index" ] && continue
  id=$(printf %s "$start" | grep -o -E -- '--resume [0-9a-f-]+' | cut -d' ' -f2)
  # The title is single-quoted when this script started the chat, double-quoted when a
  # person did; a title that is not found must not become the whole command.
  title=$(START="$start" python3 - <<'PY'
import os, re
s = os.environ["START"]
m = re.search(r"--remote-control '((?:[^']|'\\'')*)' --permission-mode", s)
if m:
    print(m.group(1).replace("'\\''", "'"))
else:
    m = re.search(r'--remote-control \\?"(.*?)\\?" --permission-mode', s)
    print(m.group(1) if m else "")
PY
)
  [ -z "$title" ] && { echo "no title found for $id; left out"; continue; }
  message=""
  [ "${POKE:-}" = 1 ] && message=" $(q "$poke")"
  cmd="env $VAR $CLAUDE --resume $id --remote-control $(q "$title") --permission-mode bypassPermissions$message; echo EXITED; sleep 600"
  tmux new-window -t claude-rc -c "$dir" -n "$title" "$cmd"
  echo "restarted $id | $title"
  sleep 3
done <<< "$rows"
tmux list-windows -t claude-rc -F "#{window_index} #{window_name}"

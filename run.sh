#!/usr/bin/env bash
set -u
APP="$(cd "$(dirname "$0")" && pwd)"
LOG="$RUNNER_TEMP/r.log"
pip install -q --disable-pip-version-check cryptography >/dev/null 2>&1
if [ "${GITHUB_EVENT_NAME:-}" = "push" ] && [ -f "$GITHUB_WORKSPACE/go" ]; then
  read -r A B C _ < "$GITHUB_WORKSPACE/go" || true
fi
[ "${A:-}" = "d" ] && A="" && B="" && C=""
MOD=app.build
[ "${A:-}" = "v" ] && MOD=app.voices && A="" && B="" && C=""
[ "${A:-}" = "s" ] && MOD=app.srccheck && A="" && B="" && C=""
[ "${A:-}" = "p" ] && MOD=app.peek && export PEEK_ID="${B:-}" && A="" && B="" && C=""
ARGS=""
[ -n "${A:-}" ] && ARGS="$ARGS --posts $A"
[ -n "${B:-}" ] && ARGS="$ARGS --reels $B"
[ -n "${C:-}" ] && ARGS="$ARGS --originals $C"

(
  set -e
  T="$HOME/.cache/t1"
  if [ ! -x "$T/bin/ffmpeg" ]; then
    mkdir -p "$T"
    curl -sSL https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz \
      | tar -xJ -C "$T" --strip-components=1
  fi
  export PATH="$T/bin:$PATH" FFMPEG_DIR="$T/bin"
  export WHISPER_DIR="$HOME/.cache/t2" FONT_DIR="$HOME/.cache/t3"
  export STATE_DIR="$GITHUB_WORKSPACE/data" RUNNER_TEMP
  mkdir -p "$STATE_DIR"
  if [ -n "${YT_COOKIES:-}" ]; then
    printf '%s' "$YT_COOKIES" > "$RUNNER_TEMP/c.txt"
    export YT_COOKIES_FILE="$RUNNER_TEMP/c.txt"
  fi
  cd "$GITHUB_WORKSPACE"
  pip install -q --disable-pip-version-check -r requirements.txt
  python -m $MOD $ARGS
) > "$LOG" 2>&1
code=$?
echo "exit=$code" >> "$LOG"
cd "$GITHUB_WORKSPACE" && python -m app.seal enc "$LOG" "$GITHUB_WORKSPACE/data/l.bin"
echo "done"

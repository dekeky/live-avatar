#!/bin/bash
# CompShare /start.d hook: keep live-avatar services up after instance reboot.
set +e
LOG_DIR=/start.d/log
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/10-ensure-live-avatar.log"
exec >>"$LOG" 2>&1
echo "[$(date '+%F %T')] ensure live-avatar start"

for i in $(seq 1 90); do
  if command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
    echo "GPU ready after ${i}s"
    break
  fi
  sleep 1
done

SUPERVISORD_BIN=/usr/bin/supervisord
CONF=/etc/supervisor/supervisord.conf

if ! supervisorctl status >/dev/null 2>&1; then
  echo "supervisord not responding, starting it"
  nohup "$SUPERVISORD_BIN" -c "$CONF" >/dev/null 2>&1 &
  for i in $(seq 1 20); do
    supervisorctl status >/dev/null 2>&1 && break
    sleep 1
  done
fi

for prog in live-avatar-tts live-avatar-web live-avatar-https; do
  state=$(supervisorctl status "$prog" 2>/dev/null | awk '{print $2}')
  echo "$prog state=$state"
  case "$state" in
    RUNNING|STARTING) ;;
    *)
      echo "starting $prog"
      supervisorctl start "$prog" || true
      ;;
  esac
done

supervisorctl status
echo "[$(date '+%F %T')] ensure done"

#!/bin/bash
# remembrancer watcher runner (invoked by cron; flock inside rem prevents overlap)
set -u
# Single source of truth for credentials: ~/.remembrancer/env (mode 600).
# REM_LLM_API_KEY must match the rig's /etc/1cat/api.key - the 1Cat vLLM
# reads its key there at service start. After a key rotation on the rig:
#   ssh ai-server "sudo -n tr -d '\\n' < /etc/1cat/api.key"  ->  update file
# (previously this line extracted the key from ~/.hermes/config.yaml
# providers.sfnx.api_key; that provider was renamed to ai-rig, silently
# yielding an empty key -> every LLM stage 401'd on 2026-12-01.)
ENVFILE="${HOME}/.remembrancer/env"
set -a
[ -f "$ENVFILE" ] && . "$ENVFILE"
set +a
: "${REM_LLM_API_KEY:?REM_LLM_API_KEY missing from ${ENVFILE}}"
exec "${HOME}/.hermes/webui/workspace/remembrancer/.venv/bin/rem" watch "$@"

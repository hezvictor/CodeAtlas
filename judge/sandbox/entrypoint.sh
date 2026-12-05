#!/bin/sh
set -eu

if [ -n "${JUDGE_SANDBOX_TOKEN:-}" ]; then
  exec /opt/go-judge \
    -http-addr 0.0.0.0:5050 \
    -mount-conf /root/.hydro/mount.yaml \
    -parallelism "${JUDGE_PARALLELISM:-2}" \
    -output-limit 32m \
    -copy-out-limit 32m \
    -src-prefix /judge-data \
    -dir /tmp/go-judge \
    -file-timeout 30m \
    -auth-token "$JUDGE_SANDBOX_TOKEN"
else
  exec /opt/go-judge \
    -http-addr 0.0.0.0:5050 \
    -mount-conf /root/.hydro/mount.yaml \
    -parallelism "${JUDGE_PARALLELISM:-2}" \
    -output-limit 32m \
    -copy-out-limit 32m \
    -src-prefix /judge-data \
    -dir /tmp/go-judge \
    -file-timeout 30m
fi

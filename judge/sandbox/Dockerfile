# Sandbox image: go-judge + the two compilers used by the first release.
# The base image ships /opt/go-judge and a default mount config; we replace the
# mount config to add the read-only testdata volume.
# Docker Hub is not reachable from the development host directly; these mirrors
# are transparent proxies and can be overridden by editing the Dockerfile.
FROM docker.1ms.run/criyle/go-judge:latest AS go-judge

FROM docker.m.daocloud.io/library/debian:12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        g++ \
        libseccomp2 \
        python3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=go-judge /opt/go-judge /opt/go-judge
COPY mount.yaml /root/.hydro/mount.yaml
COPY entrypoint.sh /entrypoint.sh

RUN chmod +x /entrypoint.sh /opt/go-judge \
    && mkdir -p /judge-data /tmp/go-judge

EXPOSE 5050
ENTRYPOINT ["/entrypoint.sh"]

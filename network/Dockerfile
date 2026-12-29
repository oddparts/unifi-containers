# UniFi Network Application as a test target: deterministic startup, a
# health signal that means "the API answers", and a shutdown that closes
# MongoDB instead of killing it.
#
# Built from the REPO ROOT, because the shipped Python package lives outside
# this directory and COPY cannot reach outside its context:
#   docker build -f network/Dockerfile -t unifi-network:local .
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

ARG DEBIAN_FRONTEND=noninteractive

ARG PKGURL=https://dl.ui.com/unifi/10.6.111/unifi_sysvinit_all.deb
ARG PKGSHA256=7948541a8e12461d4cd06e804f63b61dcc05f1c2467b4a62a17b8bdb66ae0362
# The deb's own dpkg version, the same value and format the UniFi OS images
# carry as org.unifi-containers.network-version. Rewritten with the pins by
# `unifi-containers bump-pins network`, which reads it from the deb's control
# file; the build fails if the installed package disagrees.
ARG NETWORK_VERSION=10.6.111-36015-1

ARG VERSION=dev
ARG REVISION=dev
# org.unifi-containers.interface says what a harness may rely on once it runs
# (schemas/interface.schema.json). Its source is
# unifi_containers.testing.interface("network"), and each variant restates it
# whole; a CI test fails when they disagree.
LABEL org.opencontainers.image.source="https://github.com/oddparts/unifi-containers" \
      org.opencontainers.image.title="unifi-network" \
      org.opencontainers.image.description="UniFi Network Application as a test target" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="LicenseRef-mixed" \
      org.unifi-containers.network-version="${NETWORK_VERSION}" \
      org.unifi-containers.interface='{"schema":1,"readiness":{"port":9099,"method":"GET","path":"/readyz","latched":false}}'

# The only environment this image declares. The one runtime knob —
# UNIFI_JVM_OPTS, Ubiquiti's own name — is left unset so its default lives
# only in the entrypoint. Bytecode writing is off: the package is read-only
# in practice and .pyc files would only bloat the layer.
ENV PYTHONPATH=/usr/local/lib/unifi-containers \
    PYTHONDONTWRITEBYTECODE=1 \
    READYZ_PROBE=network

RUN mkdir -p /usr/local/unifi/init.d
COPY src/unifi_runtime /usr/local/lib/unifi-containers/unifi_runtime
COPY network/docker-build.sh /usr/local/bin/docker-build.sh

# The deb requires a `unifi` account to exist. It is created at a fixed
# uid/gid and cannot be remapped at runtime; the container runs as root.
RUN set -ex \
 && mkdir -p /usr/share/man/man1/ \
 && groupadd -r unifi -g 999 \
 && useradd --no-log-init -r -u 999 -g 999 unifi \
 && chmod +rx /usr/local/bin/docker-build.sh \
 && /usr/local/bin/docker-build.sh "${PKGURL}" "${PKGSHA256}" \
 && test "$(dpkg-query -W -f '${Version}' unifi)" = "${NETWORK_VERSION}"

VOLUME ["/unifi", "/unifi/run"]

# 9099 is the readiness endpoint (unifi_runtime.readyz), not the controller's.
# It answers GET /readyz for callers that hold only a URL and so cannot read
# this image's HEALTHCHECK — a CI service container, a Kubernetes
# readinessProbe, a curl loop.
EXPOSE 6789/tcp 8080/tcp 8443/tcp 8880/tcp 8843/tcp 9099/tcp 3478/udp 10001/udp

WORKDIR /unifi

HEALTHCHECK --start-period=5m \
  CMD ["/usr/bin/python3", "-m", "unifi_runtime.healthcheck", "network"]

ENTRYPOINT ["/usr/bin/python3", "-m", "unifi_runtime.entrypoint.network"]

CMD ["unifi"]

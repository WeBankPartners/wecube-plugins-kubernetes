ARG BASE_IMAGE=registry.nysupport.wiki/wecube/monitor-exporter-sidecar:v1.1.0
FROM ${BASE_IMAGE}

USER root
RUN apk add --no-cache curl aws-cli
COPY --chmod=755 entrypoint.sh /bin/sidecar-entrypoint

USER 65534:65534

# A standalone Apache Atlas built from an Apache source release: the distribution with embedded
# HBase, Solr, ZooKeeper and Kafka (Maven profiles dist and embedded-hbase-solr), in one
# container, for the integration test only. No public image exists for the versions after 2.3.
#
#   docker build -t atlas-it:2.5.0 \
#     --build-arg ATLAS_SOURCE_URL=https://downloads.apache.org/atlas/2.5.0/apache-atlas-2.5.0-sources.tar.gz \
#     --build-arg ATLAS_SOURCE_SHA512=<the .sha512 published beside it> \
#     integration/atlas
#
# The source archive is checked against its SHA-512 before anything is built. The build takes
# some 30 minutes and several GB of disk; the image keeps only the distribution. The workflow
# .github/workflows/watch.yml (built_from_source) builds it for each version it tests.
# Same layout as the image of 2.3.0 the integration uses by default (/apache-atlas, the log in
# /apache-atlas/logs/application.log, wget for the health check), so compose.yaml starts both
# alike. It runs as a user, not root: the embedded Solr refuses root.

# Java 8: what Atlas 2.x requires to build and run. Pinned by the digest of the multi-platform
# index.
FROM maven:3.9.12-eclipse-temurin-8@sha256:5ad4be2ba5946d2513786e6e5374659a28e39ad5f3dfbc8a9109e1d3a1fde655 AS build
ARG ATLAS_SOURCE_URL
ARG ATLAS_SOURCE_SHA512
ENV MAVEN_OPTS="-Xmx2g"
WORKDIR /src
RUN test -n "$ATLAS_SOURCE_URL" && test -n "$ATLAS_SOURCE_SHA512" \
 && { command -v curl >/dev/null || { apt-get update && apt-get install -y --no-install-recommends curl; }; } \
 && curl -fsSL --retry 3 -o /tmp/atlas-sources.tar.gz "$ATLAS_SOURCE_URL" \
 && echo "$ATLAS_SOURCE_SHA512  /tmp/atlas-sources.tar.gz" | sha512sum -c - \
 && tar -xzf /tmp/atlas-sources.tar.gz --strip-components 1 -C /src \
 && rm /tmp/atlas-sources.tar.gz
# The tests, the documentation site and the licence audit are not built: only the distribution.
RUN mvn -B --no-transfer-progress \
      -Dmaven.repo.local=/tmp/m2 -DskipTests -DskipDocs -Drat.skip=true \
      -Pdist,embedded-hbase-solr package \
 && mkdir /apache-atlas \
 && tar -xzf distro/target/apache-atlas-*-server.tar.gz --strip-components 1 -C /apache-atlas \
 && rm -rf /tmp/m2

FROM eclipse-temurin:8-jre-jammy@sha256:39e88709ef8f55a5d0f5440644a8b202df71495da7a8276945cde80a19969e74
LABEL org.opencontainers.image.title="apache-atlas (integration test)" \
      org.opencontainers.image.description="Apache Atlas built from its source release, embedded HBase and Solr" \
      org.opencontainers.image.licenses="Apache-2.0"
# python3: Atlas's start scripts; procps and lsof: HBase's and Solr's; wget: the health check.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 procps lsof wget \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10002 atlas
COPY --from=build --chown=atlas:atlas /apache-atlas /apache-atlas
USER atlas
WORKDIR /apache-atlas
EXPOSE 21000
CMD ["/bin/bash", "-c", "/apache-atlas/bin/atlas_start.py && exec tail -fF /apache-atlas/logs/application.log"]

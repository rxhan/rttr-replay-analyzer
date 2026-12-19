# Builds the headless simulator (replay-stats) for one RTTR revision into the "engines" volume.
# Same base as sandbox/Dockerfile: the engine uses the glibc of the sandbox image.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake ninja-build ccache git ca-certificates gettext \
      libboost-filesystem-dev libboost-iostreams-dev libboost-locale-dev libboost-program-options-dev \
      libboost-nowide-dev libboost-system-dev libbz2-dev liblua5.3-dev libicu-dev \
      libsdl2-dev libsdl2-mixer-dev libcurl4-openssl-dev libminiupnpc-dev
RUN useradd --uid 10001 --create-home app && mkdir -p /engines /cache /requests && chown app:app /engines /cache /requests
COPY build_engine.sh watch.sh camelcase.sed /opt/engine/
COPY patches /opt/engine/patches
COPY replay-stats /opt/engine/replay-stats
USER app
ENV CCACHE_DIR=/cache/ccache CCACHE_MAXSIZE=2G
ENTRYPOINT ["bash", "/opt/engine/build_engine.sh"]

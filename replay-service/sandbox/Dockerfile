# Analyses untrusted replays. Runs without network, database or access to other jobs.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pil fonts-dejavu-core \
      && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home app && mkdir -p /spool /engines && chown app:app /spool /engines
COPY --from=analyzer rttr_replay.py analyze.py sim.py insights.py career.py report_template.html /opt/analyzer/
COPY --from=maps rttr_map.py map_report.py terrains.json /opt/maps/
COPY runner.py /opt/sandbox/
USER app
ENV HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 ANALYZER_DIR=/opt/analyzer MAPS_DIR=/opt/maps ENGINES_DIR=/engines SPOOL_DIR=/spool
CMD ["python3", "/opt/sandbox/runner.py"]

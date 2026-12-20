FROM python:3.13-slim-trixie
RUN useradd --uid 10001 --create-home app && mkdir -p /spool /engines /requests && chown app:app /spool /engines /requests
COPY worker.py /app/
USER app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/app/worker.py"]

# Two services: the worker (no packages needed) and the admin pages
FROM python:3.13-slim-trixie
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN useradd --uid 10001 --create-home app && mkdir -p /spool /engines /requests /cache /admin \
      && chown app:app /spool /engines /requests /cache /admin
COPY *.py /app/
COPY templates /app/templates
COPY static /app/static
COPY --from=site style.css /app/static/
WORKDIR /app
USER app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/app/worker.py"]

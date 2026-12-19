FROM python:3.13-slim-trixie
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN useradd --uid 10001 --create-home app && mkdir -p /data /spool /engines /requests && chown app:app /data /spool /engines /requests
COPY *.py /app/
COPY templates /app/templates
COPY static /app/static
WORKDIR /app
USER app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "8", "--timeout", "300", "--worker-tmp-dir", "/tmp", "--no-control-socket", "app:app"]

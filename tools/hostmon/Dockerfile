# TapTap host monitor agent (Platform › Server). Standard-library Python plus journalctl, nothing else.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC

# journalctl only (from the systemd package): reads the host's journal files, mounted read-only.
RUN apt-get update \
    && apt-get install -y --no-install-recommends systemd \
    && rm -rf /var/lib/apt/lists/* /var/log/journal

WORKDIR /app
COPY agent.py /app/agent.py

EXPOSE 9100
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9100/health', timeout=4)"

CMD ["python", "-I", "/app/agent.py"]

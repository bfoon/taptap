# TapTap disk helper (Platform › Server › Disk). Standard-library Python, nothing else.
FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC

WORKDIR /app
COPY janitor.py /app/janitor.py

EXPOSE 9300
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9300/health', timeout=4)"

CMD ["python", "-I", "/app/janitor.py"]

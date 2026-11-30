# TapTap backup helper (Platform › Server › Backups). Built on the same PostgreSQL image as the database, so
# pg_dump / pg_restore are exactly its version; plus Python (standard library only).
FROM postgres:16-alpine

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN apk add --no-cache python3

WORKDIR /app
COPY service.py /app/service.py

EXPOSE 9200
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9200/health', timeout=4)"

# not the postgres server's entrypoint: this container only runs the helper
ENTRYPOINT []
CMD ["python3", "-I", "/app/service.py"]

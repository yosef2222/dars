FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./frontend/
RUN ./node_modules/.bin/esbuild frontend/livekit.js --bundle --minify --format=esm --outfile=livekit.js --legal-comments=eof

FROM python:3.12-slim-bookworm AS application
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY accounts/ ./accounts/
COPY catalog/ ./catalog/
COPY classroom/ ./classroom/
COPY config/ ./config/
COPY contracts/ ./contracts/
COPY core/ ./core/
COPY lessons/ ./lessons/
COPY payments/ ./payments/
COPY recordings/ ./recordings/
COPY reviews/ ./reviews/
COPY scheduling/ ./scheduling/
COPY teachers/ ./teachers/
COPY whiteboard/ ./whiteboard/
COPY templates/ ./templates/
COPY locale/ ./locale/
COPY assets/ ./assets/
COPY static/ ./static/
COPY deploy/healthcheck.py ./deploy/healthcheck.py
COPY deploy/check_installation.py ./deploy/check_installation.py
COPY deploy/check_remote_video.py ./deploy/check_remote_video.py
COPY deploy/check_remote_recording.py ./deploy/check_remote_recording.py
COPY deploy/backup_schema.py ./deploy/backup_schema.py
COPY deploy/check_backup_fixture.py ./deploy/check_backup_fixture.py
COPY deploy/check_board_fixture.py ./deploy/check_board_fixture.py
COPY deploy/check_smtp.py ./deploy/check_smtp.py
COPY manage.py ./
COPY --from=frontend /build/livekit.js ./static/vendor/livekit.js
# A throwaway build value is scoped to these commands, never a runtime key.
RUN DJANGO_SECRET_KEY=static-build-only DJANGO_DEBUG=1 python manage.py compile_translations \
 && DJANGO_SECRET_KEY=static-build-only DJANGO_DEBUG=1 python manage.py collectstatic --noinput \
 && DJANGO_SECRET_KEY=metadata-build-only DJANGO_DEBUG=1 python deploy/backup_schema.py > deploy/backup-fields.json \
 && groupadd --gid 10001 dars && useradd --uid 10001 --gid dars --no-create-home dars \
 && mkdir -p /data/private /data/emails /data/recording-work && chmod 700 /data/recording-work && chown -R dars:dars /data
USER 10001:10001
EXPOSE 8000
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]

FROM postgres:18-bookworm AS maintenance
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-psycopg \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 dars && useradd --uid 10001 --gid dars --no-create-home dars \
 && mkdir -p /data/private && chown -R dars:dars /data && chmod 700 /data/private
WORKDIR /tools
COPY core/__init__.py core/backup_io.py core/container_backup.py ./core/
COPY --from=application /app/deploy/backup-fields.json ./backup-fields.json
USER 10001:10001
ENTRYPOINT ["python3", "-m", "core.container_backup"]
CMD ["create"]

FROM caddy:2-alpine AS proxy
COPY --from=application /app/staticfiles/ /srv/static/
COPY deploy/Caddyfile /etc/caddy/Caddyfile

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && update-ca-certificates \
    && python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /var/lib/apt/lists/* /usr/local/lib/python3.12/ensurepip

FROM base AS player
COPY frontend/package-lock.json /sources/package-lock.json
COPY build/fetch_player.py /sources/fetch_player.py
RUN --mount=type=bind,source=build/cache,target=/cache,readonly \
    python /sources/fetch_player.py --lock /sources/package-lock.json --output /assets --archive /cache/player.tgz

FROM base AS runtime
WORKDIR /app
COPY requirements*.txt .
COPY build/install_dependencies.py /tmp/install_dependencies.py
RUN python /tmp/install_dependencies.py requirements-bootstrap.txt requirements.txt \
    && rm /tmp/install_dependencies.py
COPY *.py /app/
COPY templates /app/templates
COPY static /app/static
COPY frontend/package*.json /app/frontend/
COPY security-rebuild.json /app/security-rebuild.json
COPY --from=player /assets/ /app/static/vendor/
RUN useradd --uid 10001 --create-home homemovies
USER homemovies
EXPOSE 5000
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "4", "--timeout", "60", "app:create_runtime_app()"]

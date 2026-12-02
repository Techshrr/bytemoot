# Multistage foundation; build intentionally requires actual Django code and reviewed uv.lock.
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:7249d5587b78209a006dc4a3b5340678f84ea729239193aa559962cd8c1fce50
FROM ${PYTHON_IMAGE} AS builder
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
# Review and pin upstream image digests prior to a real release.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /usr/local/bin/
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . /app
RUN uv sync --locked --no-dev --no-editable

FROM ${PYTHON_IMAGE} AS production
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/venv/bin:$PATH UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* \
       /usr/local/lib/python3.13/site-packages/setuptools* \
       /usr/local/lib/python3.13/ensurepip \
       /usr/local/bin/pip*
RUN addgroup --system bytemoot && adduser --system --ingroup bytemoot --home /app bytemoot
COPY --from=builder /opt/venv /opt/venv
COPY --chown=bytemoot:bytemoot . /app
RUN install -d -o bytemoot -g bytemoot /app/staticfiles
RUN install -d -m 0700 -o bytemoot -g bytemoot /app/private /app/private/media
USER bytemoot
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]

FROM production AS development
USER root
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /usr/local/bin/
RUN uv sync --locked --all-groups && chown -R bytemoot:bytemoot /opt/venv
USER bytemoot
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

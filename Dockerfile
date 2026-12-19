# syntax=docker/dockerfile:1.7
ARG PYTHON_VERSION=3.12

FROM ghcr.io/astral-sh/uv:0.5.30-python${PYTHON_VERSION}-bookworm-slim AS builder

ARG SETUPTOOLS_SCM_PRETEND_VERSION
ENV SETUPTOOLS_SCM_PRETEND_VERSION_FOR_BLOOM_LIMS=${SETUPTOOLS_SCM_PRETEND_VERSION} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates git libpq-dev \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN unset SETUPTOOLS_SCM_PRETEND_VERSION && uv sync --frozen --no-dev --no-install-project

COPY config ./config
COPY bloom_lims ./bloom_lims
COPY main.py ./main.py
COPY static ./static
COPY templates ./templates
RUN unset SETUPTOOLS_SCM_PRETEND_VERSION && uv sync --frozen --no-dev

FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ARG SETUPTOOLS_SCM_PRETEND_VERSION
ARG BLOOM_BUILD_BRANCH
ARG BLOOM_BUILD_SHA
RUN test -n "$SETUPTOOLS_SCM_PRETEND_VERSION" \
    && test -n "$BLOOM_BUILD_BRANCH" \
    && test -n "$BLOOM_BUILD_SHA"
ENV BLOOM_BUILD_VERSION=${SETUPTOOLS_SCM_PRETEND_VERSION} \
    BLOOM_BUILD_BRANCH=${BLOOM_BUILD_BRANCH} \
    BLOOM_BUILD_SHA=${BLOOM_BUILD_SHA}

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN addgroup --system daylily && adduser --system --ingroup daylily --home /app daylily
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder --chown=daylily:daylily /app /app
COPY --chown=daylily:daylily docker/entrypoint.sh /entrypoint.sh
# The EC2 deployment runs this image under the Ubuntu host UID.
RUN chmod -R a+rX /app && chmod 0755 /entrypoint.sh
USER daylily

EXPOSE 8912
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "bloom_lims.container_entry"]

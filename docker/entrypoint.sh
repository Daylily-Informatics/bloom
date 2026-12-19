#!/usr/bin/env sh
set -eu

: "${DAYLILY_SERVICE_NAME:?DAYLILY_SERVICE_NAME is required}"
: "${DAYLILY_ENV:?DAYLILY_ENV is required}"
: "${DAYLILY_RUNTIME_CLASS:?DAYLILY_RUNTIME_CLASS is required}"
: "${BLOOM_CONFIG_PATH:?BLOOM_CONFIG_PATH is required}"
: "${HOST:?HOST is required}"
: "${PORT:?PORT is required}"
: "${OTEL_EXPORTER_OTLP_ENDPOINT:?OTEL_EXPORTER_OTLP_ENDPOINT is required}"

export OTEL_SERVICE_NAME="${OTEL_SERVICE_NAME:-$DAYLILY_SERVICE_NAME}"
export OTEL_RESOURCE_ATTRIBUTES="service.name=${OTEL_SERVICE_NAME},deployment.environment=${DAYLILY_ENV},service.version=${DAYLILY_RELEASE_SHA:-unknown}"
export LOG_FORMAT="${LOG_FORMAT:-json}"

exec "$@"

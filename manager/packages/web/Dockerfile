# syntax=docker/dockerfile:1
#
# Build context is the repo root (npm workspace), e.g.:
#   docker build -f packages/web/Dockerfile -t ghcr.io/dasomel/beluga-manager-web:local-verify .
#
# This package is a static Vite SPA build (`vite build` -> packages/web/dist/), not a
# long-running Node process, so only the build stage needs Node; the runtime stage is a
# static file server with no JS runtime at all.

FROM node:26.15.0-alpine@sha256:df75aada7d777a1df91caffb68473c444bd6c9704280d878e6d66b4f638a58d3 AS build
WORKDIR /app

# @beluga-manager/web depends on @beluga-manager/domain-api (workspace protocol) purely
# for shared Zod-derived types (src/api/types.ts, hooks.ts, components/*, views/*) via the
# "./schema" export, which resolves to domain-api's raw TypeScript source, not compiled
# JS (see packages/domain-api/package.json "exports"). npm's workspace symlink still
# requires that source physically present at build time, or typecheck fails with
# "Cannot find module '@beluga-manager/domain-api/schema'" (confirmed by building without
# it) -- so both packages are copied into this build stage, even though the runtime stage
# below ships neither Node nor either package's source.
COPY package.json package-lock.json ./
COPY packages/web/package.json packages/web/package.json
COPY packages/domain-api/package.json packages/domain-api/package.json
RUN npm ci --workspace=packages/web --include-workspace-root

COPY tsconfig.base.json ./
COPY packages/domain-api packages/domain-api
COPY packages/web packages/web

# "build": "tsc --noEmit && vite build" (packages/web/package.json) -- typecheck then the
# real Vite production build. Vite copies public/* (incl. config.json) into dist/ as-is.
RUN npm run build --workspace=packages/web

# nginx over a Node static-file server: this stage ships zero JS runtime, nginx:alpine is
# ~40MB, and SPA history-fallback is a single `try_files` line -- there's no server-side
# logic here to justify carrying Node into a purely-static-files image.
FROM nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8 AS runtime

COPY --from=build /app/packages/web/dist /usr/share/nginx/html
# nginx:alpine's entrypoint renders /etc/nginx/templates/*.template into /etc/nginx/conf.d/ with
# envsubst (only variables defined in the environment, so nginx's own $uri is untouched).
COPY packages/web/nginx.conf /etc/nginx/templates/default.conf.template
# Drop the stock default.conf so it can never be served instead of ours: when conf.d is not writable the
# entrypoint only logs an error and nginx falls back to it, and Podman's tmpfs copy-up would keep the root-owned
# file and block the render. conf.d must be writable at runtime (cluster: emptyDir, compose: tmpfs).
RUN rm /etc/nginx/conf.d/default.conf

# CSP connect-src (see nginx.conf). Override at deploy time to add the OIDC issuer origin and,
# if it is a different origin, the Domain API origin. Must match /config.json.
ENV CSP_CONNECT_SRC="'self'"
# Render only CSP_* variables into the template, never other environment values.
ENV NGINX_ENVSUBST_FILTER="^CSP_"
# Fails the start on a malformed CSP_CONNECT_SRC (runs before 20-envsubst-on-templates.sh).
COPY --chmod=755 packages/web/docker/15-validate-csp-connect-src.sh /docker-entrypoint.d/15-validate-csp-connect-src.sh

EXPOSE 80

# 127.0.0.1, not localhost: this nginx.conf only has `listen 80;` (IPv4), matching
# nginx:alpine's own stock default.conf, so a `localhost` that resolves to the IPv6
# loopback first gets connection-refused inside the container -- confirmed by hitting
# this exact failure with `localhost` before switching to an explicit IPv4 address.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget --no-verbose --tries=1 --spider http://127.0.0.1/ || exit 1

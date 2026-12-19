# syntax=docker/dockerfile:1

# ---- deps: install exactly what package-lock.json specifies -----------------
FROM node:24-trixie-slim AS deps
WORKDIR /app
RUN chown node:node /app
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

# ---- dev: Next.js dev server (source is bind-mounted by docker-compose) -----
FROM deps AS dev
ENV NEXT_TELEMETRY_DISABLED=1
COPY --chown=node:node . .
# Pre-create so the anonymous volume for .next is owned by the node user.
RUN mkdir -p .next
EXPOSE 3000
CMD ["npm", "run", "dev"]

# ---- build / prod: `next build` + `next start` (private pilot / production) --
# BACKEND_URL is baked into the rewrite at build time (see next.config.ts).
FROM deps AS build
ENV NEXT_TELEMETRY_DISABLED=1
ARG BACKEND_URL=http://backend:8000
ENV BACKEND_URL=${BACKEND_URL}
COPY --chown=node:node . .
RUN npm run build

FROM build AS prod
ENV NODE_ENV=production
EXPOSE 3000
CMD ["npm", "run", "start", "--", "--hostname", "0.0.0.0"]

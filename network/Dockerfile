FROM node:26.13.1-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS build

WORKDIR /app/network

COPY package.json package-lock.json ./
RUN npm ci

COPY tsconfig.json ./
COPY src ./src
RUN npm run build

FROM node:26.13.1-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS runtime

ENV NODE_ENV=production
WORKDIR /app/network

COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

COPY --from=build /app/network/dist ./dist

# Drop root before the worker starts. Everything above runs as root because the
# install and the copy need to write into /app/network; the worker itself only
# reads them, so it has no reason to keep the privilege. `node` (uid 1000) ships
# with the official image, so this needs no useradd.
USER node

CMD ["npm", "run", "event-outbox:worker"]

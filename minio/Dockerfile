# MinIO as BIDAS runs it: the exact upstream release production ran before,
# with ONE change -- its built-in console (the github.com/minio/console Go
# module, compiled into the server) gets back a "Change Password" for every
# user. Everything else is upstream, byte for byte where it can be: the
# final image is the original release image with only /usr/bin/minio
# replaced, so mc, the entrypoint and the healthcheck are untouched.
#
# Upstream is AGPL-3.0; patches/ and this file are the modified source.
# To move to a newer MinIO, see "Patched MinIO" in the README.

#  The image production ran before the patch. Kept as the base, and kept
#  (tagged bidas-minio:rollback) as the way back.
ARG MINIO_BASE=minio/minio@sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e

FROM golang:1.24-alpine AS src
ARG MINIO_TAG=RELEASE.2025-09-07T16-13-09Z
ARG MINIO_COMMIT=07c3a429bfed433e49018cb0f78a52145d4bedeb
#  The console version that release's go.mod requires; checked below.
ARG CONSOLE_VERSION=v1.7.7-0.20250905210349-2017f33b26e1
RUN apk add --no-cache git patch
RUN git clone --depth 1 --branch "$MINIO_TAG" https://github.com/minio/minio.git /minio \
 && test "$(git -C /minio rev-parse HEAD)" = "$MINIO_COMMIT" \
 && grep -q "github.com/minio/console $CONSOLE_VERSION" /minio/go.mod
RUN cd /minio && dir="$(go mod download -json "github.com/minio/console@$CONSOLE_VERSION" | sed -n 's/.*"Dir": "\(.*\)".*/\1/p')" \
 && cp -r "$dir" /console && chmod -R u+w /console
COPY patches /patches
RUN cd /console && for p in /patches/console-*.patch; do patch -p1 --forward < "$p" || exit 1; done

FROM node:24-alpine AS ui
WORKDIR /app
RUN apk add --no-cache git && corepack enable
COPY --from=src /console/web-app/package.json /console/web-app/yarn.lock /console/web-app/.yarnrc.yml ./
#  github.com/minio/mds, the console's UI kit, has been deleted. The same
#  commit lives on in the community fork the standalone console uses; the
#  lockfile still pins it by commit, so this is the identical code.
RUN sed -i 's#github.com/minio/mds.git#github.com/georgmangold/mds.git#g' package.json yarn.lock \
 && grep -q 'commit=400914d72cb3ffa27d600e0ae1f17ece2182ec22' yarn.lock
RUN YARN_CHECKSUM_BEHAVIOR=update yarn install
COPY --from=src /console/web-app .
RUN rm -rf build && yarn build

FROM golang:1.24-alpine AS build
ARG MINIO_TAG=RELEASE.2025-09-07T16-13-09Z
ARG BIDAS_PATCH=bidas.1
RUN apk add --no-cache git
COPY --from=src /minio /minio
COPY --from=src /console /console
RUN rm -rf /console/web-app/build
COPY --from=ui /app/build /console/web-app/build
WORKDIR /minio
RUN go mod edit -replace github.com/minio/console=/console && go mod download
#  Same flags as upstream's own build; the version reads
#  RELEASE.<date>.bidas.N so a patched server is never mistaken for stock.
RUN v="$(echo "${MINIO_TAG#RELEASE.}" | sed 's/T\([0-9][0-9]\)-\([0-9][0-9]\)-\([0-9][0-9]\)Z/T\1:\2:\3Z/')" \
 && CGO_ENABLED=0 MINIO_RELEASE=RELEASE MINIO_HOTFIX="$BIDAS_PATCH" \
    go build -tags kqueue -trimpath --ldflags "$(MINIO_RELEASE=RELEASE MINIO_HOTFIX=$BIDAS_PATCH go run buildscripts/gen-ldflags.go "$v")" -o /minio/minio

FROM ${MINIO_BASE}
LABEL org.opencontainers.image.description="MinIO RELEASE.2025-09-07T16-13-09Z + BIDAS console patch (change password)" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
COPY --from=build /minio/minio /usr/bin/minio

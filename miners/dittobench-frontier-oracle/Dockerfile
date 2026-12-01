# Pure-Go, zero-dependency lean memory-only frontier oracle harness for SN118.
# Compiles statically into a digest-pinned distroless nonroot runtime image.
FROM golang:1.27.3-alpine@sha256:b8c9b82affbbb82a020bbcf998dad2ba9516944ac7e883524642a481a9505e9c AS build
WORKDIR /src
COPY go.mod ./
COPY . .
RUN CGO_ENABLED=0 GOPROXY=off go build -trimpath -ldflags="-s -w" -o /dittobench-frontier-oracle .

FROM gcr.io/distroless/static:nonroot@sha256:d62067879de890a1def9da0e7766b7d20810a5e5555cef8506b752437d7a3e88
COPY --from=build /dittobench-frontier-oracle /dittobench-frontier-oracle
EXPOSE 8080
USER nonroot:nonroot
ENTRYPOINT ["/dittobench-frontier-oracle"]

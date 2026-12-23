FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    g++ make libcurl4-openssl-dev libsqlite3-dev
WORKDIR /src
COPY Makefile *.h *.cpp ./
RUN make build/device

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends libcurl4 libsqlite3-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/device /usr/local/bin/device
CMD ["device"]

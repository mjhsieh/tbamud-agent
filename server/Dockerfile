FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    git \
    libcrypt-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/tbamud

ARG TBAMUD_COMMIT=ebb89782c772ea76e580524e13e1f71ba1dc5917
RUN git init \
    && git remote add origin https://github.com/tbamud/tbamud.git \
    && git fetch --depth 1 origin "${TBAMUD_COMMIT}" \
    && git checkout FETCH_HEAD

RUN ./configure && make -C src -j"$(nproc)"

EXPOSE 4000

CMD ["/opt/tbamud/bin/circle", "4000"]

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    git \
    libcrypt-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/tbamud

RUN git clone --depth 1 https://github.com/tbamud/tbamud.git .

RUN ./configure && make -C src -j"$(nproc)"

EXPOSE 4000

CMD ["/opt/tbamud/bin/circle", "4000"]

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

# xvfb: a screen for ikemen to draw on, ffmpeg grabs frames from it, mesa renders opengl without a gpu,
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb xauth ffmpeg libgl1 libgl1-mesa-dri libglx-mesa0 libegl1 libgl1-mesa-glx \
        libgtk-3-0 curl unzip xz-utils ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 7-zip opens the rar/7z fighters come in. debian's libarchive can't decode a lot of older rars
ARG SEVENZIP_VERSION=26.06
ARG SEVENZIP_SHA256=2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e
RUN curl -fsSL -o /tmp/7z.tar.xz \
        "https://github.com/ip7z/7zip/releases/download/${SEVENZIP_VERSION}/7z$(echo ${SEVENZIP_VERSION} | tr -d .)-linux-x64.tar.xz" \
    && echo "${SEVENZIP_SHA256}  /tmp/7z.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/7z.tar.xz -C /usr/local/bin 7zz \
    && rm /tmp/7z.tar.xz

# ikemen go (open source mugen engine) for /fight, checked against the release's published hash
ARG IKEMEN_VERSION=v1.0.0
ARG IKEMEN_SHA256=cc533c1a2ab84d63cbf9126d9dcb3f2dcc1a41c6206f2da419b0c91084f193e4
RUN curl -fsSL -o /tmp/ikemen.zip \
        "https://github.com/ikemen-engine/Ikemen-GO/releases/download/${IKEMEN_VERSION}/Ikemen_GO-${IKEMEN_VERSION}-linux.zip" \
    && echo "${IKEMEN_SHA256}  /tmp/ikemen.zip" | sha256sum -c - \
    && unzip -q /tmp/ikemen.zip -d /opt/ikemen \
    && rm /tmp/ikemen.zip \
    && chmod +x /opt/ikemen/Ikemen_GO_Linux

ENV IKEMEN_DIR=/opt/ikemen

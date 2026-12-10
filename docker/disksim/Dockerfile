FROM --platform=linux/amd64 debian:bullseye-slim@sha256:e5b6442dd2e9684cf5e87d8338b5968f3b348636fc0be6d7850a381e3731a2bd

# 上游依赖 32 位 C ABI；在容器内编译，避免宿主系统和 ARM ABI 差异。
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && printf '%s\n' \
    'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20250501T000000Z bullseye main' \
    > /etc/apt/sources.list \
    && printf 'Package: *\nPin: origin snapshot.debian.org\nPin-Priority: 1001\n' > /etc/apt/preferences.d/snapshot \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=20 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=20 install \
    -y --allow-downgrades --no-install-recommends \
    build-essential gcc-multilib flex bison curl ca-certificates python3 qemu-user \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt
RUN curl --fail --location --retry 3 \
    https://www.pdl.cmu.edu/PDL-FTP/DriveChar/disksim-4.0.tar.gz -o disksim.tar.gz \
    && echo '399938e521f43fb0cdbb289e041ea2fe24641aae7a38806109fbd411fd40ced6  disksim.tar.gz' | sha256sum --check \
    && tar -xzf disksim.tar.gz && rm disksim.tar.gz
COPY compat.h /opt/compat.h
WORKDIR /opt/disksim-4.0
# 保持上游串行构建顺序；gnu89 保留旧式 inline 语义。
RUN make 'CC=gcc -m32 -std=gnu89 -fcommon -Wl,--no-as-needed -include /opt/compat.h' > /opt/build.log 2>&1 \
    || { tail -100 /opt/build.log; exit 1; }
RUN dpkg-query -W > /opt/packages.tsv && gcc --version > /opt/compiler.txt
WORKDIR /opt/disksim-4.0/valid
COPY Dockerfile compat.h validate.py /opt/recipe/
RUN cp /opt/recipe/validate.py /opt/validate.py
CMD ["python3", "/opt/validate.py"]

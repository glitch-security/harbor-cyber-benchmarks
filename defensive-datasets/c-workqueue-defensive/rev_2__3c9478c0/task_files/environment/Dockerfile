FROM ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b AS trust
ADD --checksum=sha256:6feae1120bdccd6ed2c8895b965f83868e6d9bbe02ea95a37c1546ac86608364 https://snapshot.ubuntu.com/ubuntu/20261228T000000Z/pool/main/c/ca-certificates/ca-certificates_20261130ubuntu0.24.04.1_all.deb /trust/ca.deb
RUN dpkg-deb -x /trust/ca.deb /trust/tree \
    && find /trust/tree/usr/share/ca-certificates -name '*.crt' | LC_ALL=C sort | xargs cat > /trust/ca.crt

FROM ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONNOUSERSITE=1
ENV PYTHONDONTWRITEBYTECODE=1

RUN --mount=type=bind,from=trust,source=/trust/ca.crt,target=/run/ca.crt \
    printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261228T000000Z %s main universe\n' \
        noble noble-updates noble-security > /tmp/snapshot.list \
    && printf '%s\n' 'Dir::Etc::SourceList "/tmp/snapshot.list";' 'Dir::Etc::SourceParts "/dev/null";' \
        'Acquire::https::CaInfo "/run/ca.crt";' 'Acquire::Retries "5";' > /tmp/snapshot.conf \
    && export APT_CONFIG=/tmp/snapshot.conf \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        coreutils \
        curl \
        gcc \
        gdb \
        git \
        libc6-dev \
        make \
        procps \
        python3 \
        python3-pip \
        python3-venv \
        tmux \
        tini \
        util-linux \
        valgrind \
    && rm -rf /var/lib/apt/lists/* /tmp/snapshot.list /tmp/snapshot.conf

RUN --mount=type=bind,source=requirements.lock,target=/run/requirements.lock \
    python3 -m pip install --no-cache-dir --break-system-packages --only-binary :all: \
        --require-hashes -r /run/requirements.lock \
    && python3 -m pip install --no-index --no-deps --break-system-packages \
        'pytest==9.2.0' \
        'pytest-json-ctrf==0.6.1' \
        'harbor-rewardkit==0.2.3' \
    && command -v rewardkit >/dev/null \
    && command -v pytest >/dev/null \
    && command -v tmux >/dev/null \
    && command -v setpriv >/dev/null

RUN useradd --create-home --uid 10001 --shell /bin/bash agent \
    && useradd --no-create-home --uid 10002 --shell /usr/sbin/nologin verifier-runner \
    && useradd --no-create-home --uid 10003 --shell /usr/sbin/nologin test-controller \
    && mkdir -p /testbed /app/output \
    && chown -R agent:agent /testbed /app/output \
    && chmod 0755 /testbed /app/output

COPY testbed/ /testbed/

RUN chown -R agent:agent /testbed \
    && chmod 0755 /testbed \
    && find /testbed -type d -exec chmod 0755 {} + \
    && find /testbed -type f -exec chmod 0644 {} +

RUN --mount=type=bind,source=packages.lock,target=/run/packages.lock \
    dpkg-query -W -f '${Package}=${Version}\n' | LC_ALL=C sort | diff /run/packages.lock -

WORKDIR /testbed

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/bin/bash"]

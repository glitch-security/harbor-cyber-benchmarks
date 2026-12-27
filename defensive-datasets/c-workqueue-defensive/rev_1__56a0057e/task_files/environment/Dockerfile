FROM ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONNOUSERSITE=1
ENV PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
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
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir --break-system-packages \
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

WORKDIR /testbed

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/bin/bash"]

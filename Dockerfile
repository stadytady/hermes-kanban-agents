FROM ubuntu:26.04

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bash build-essential ca-certificates curl git libseccomp2 python3 python3-yaml \
    util-linux unzip xz-utils && rm -rf /var/lib/apt/lists/*

ENV HOME=/home/ubuntu HERMES_HOME=/home/ubuntu/.hermes \
    PATH=/home/ubuntu/.local/bin:/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8
USER ubuntu
WORKDIR /home/ubuntu
COPY iac/defaults.yml /opt/bundle/iac/defaults.yml
RUN set -eu; \
    rev=$(python3 -c 'import yaml; print(yaml.safe_load(open("/opt/bundle/iac/defaults.yml"))["hermes_revision"])'); \
    digest=$(python3 -c 'import yaml; print(yaml.safe_load(open("/opt/bundle/iac/defaults.yml"))["installer_sha256"])'); \
    curl -fsSL --retry 4 "https://raw.githubusercontent.com/NousResearch/hermes-agent/$rev/scripts/install.sh" -o /tmp/install.sh; \
    echo "$digest  /tmp/install.sh" | sha256sum -c -; \
    bash /tmp/install.sh --commit "$rev" --non-interactive --no-gateway-service --skip-browser --skip-computer-use; \
    test "$(git -C "$HERMES_HOME/hermes-agent" rev-parse HEAD)" = "$rev"; \
    hermes --version; \
    for role in orchestrator implementer reviewer; do \
      hermes profile create "$role" --no-alias --no-credentials; \
    done

COPY docker/start.py /opt/bundle/start.py
COPY iac/demo.sh iac/merge_config.py /opt/bundle/iac/
COPY profiles/ /opt/bundle/profiles/
COPY plugins/ticket-roles/ /opt/bundle/plugins/ticket-roles/
COPY tests/ /opt/bundle/tests/
HEALTHCHECK --interval=10s --timeout=5s --start-period=120s --retries=5 \
  CMD ["python3","-c","import socket; socket.create_connection(('127.0.0.1',9119),3).close()"]
ENTRYPOINT ["python3", "/opt/bundle/start.py"]

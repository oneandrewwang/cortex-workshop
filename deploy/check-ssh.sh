#!/usr/bin/env bash
# Exercise the unprivileged Ubuntu instructions in a disposable CI container.
# No cloud provider, forwarded agent, shared directory or existing SSH config.
set -euo pipefail
umask 077
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
lab=$(mktemp -d)
box=$(docker run -d --rm -p 127.0.0.1::22 ubuntu:24.04 sleep 900)
trap 'docker stop "$box" >/dev/null' EXIT
docker exec "$box" bash -euc '
  export DEBIAN_FRONTEND=noninteractive
  apt-get -qq -o Acquire::Retries=3 update
  apt-get -qq -o Acquire::Retries=3 install -y --no-install-recommends openssh-server ca-certificates python3.12 >/dev/null
  useradd -m -s /bin/bash learner
  install -d -m 700 -o learner -g learner /home/learner/.ssh /home/learner/.local/bin
  mkdir -p /run/sshd
'
docker cp -L "$(command -v uv)" "$box:/home/learner/.local/bin/uv"
docker exec "$box" chmod 755 /home/learner/.local/bin/uv
port=$(docker port "$box" 22/tcp)
[[ $port == 127.0.0.1:* ]]
port=${port##*:}
# Trust the container's own public key via Docker, never a first network reply.
printf '[127.0.0.1]:%s ' "$port" > "$lab/hosts"
docker exec "$box" cat /etc/ssh/ssh_host_ed25519_key.pub >> "$lab/hosts"
for alias in skybox sky-writer; do
    ssh-keygen -q -t ed25519 -N '' -f "$lab/$alias"
    printf 'Host %s\n    IdentityFile %s/%s\n' "$alias" "$lab" "$alias" >> "$lab/config"
done
cat >> "$lab/config" <<EOF
Host *
    HostName 127.0.0.1
    Port $port
    User learner
    ForwardAgent no
    IdentityAgent none
    IdentitiesOnly yes
    BatchMode yes
    UserKnownHostsFile $lab/hosts
    StrictHostKeyChecking yes
    ConnectTimeout 10
EOF
{
    cat "$lab/skybox.pub"
    printf '%s ' 'restrict,command="cd /home/learner/cortex-workshop && exec .venv/bin/python -m cortex --db /home/learner/cortex-lab-data/brain.db receive --project sky --source laptop"'
    cat "$lab/sky-writer.pub"
} | docker exec -i -u learner "$box" bash -c 'umask 077; cat > ~/.ssh/authorized_keys'
docker exec -d "$box" /usr/sbin/sshd -D -o PasswordAuthentication=no -o PermitRootLogin=no
# Limit this lab's SSH calls (including the relay subprocess) to its own config.
printf '#!/bin/sh\nexec /usr/bin/ssh -F "%s/config" "$@"\n' "$lab" > "$lab/ssh"
chmod 700 "$lab/ssh"
export PATH="$lab:$PATH"
for attempt in {1..15}; do
    if [[ $(ssh -T skybox whoami) == learner ]]; then break; fi
    sleep 1
done
[[ $(ssh -T skybox whoami) == learner ]]
upload() {
    git archive --format=tar HEAD | ssh -T skybox \
        'umask 077 && mkdir "$HOME/cortex-workshop" && tar -xf - -C "$HOME/cortex-workshop"'
}
upload
if upload 2>/dev/null; then echo 'Overwrote an existing checkout'; exit 1; fi
ssh -T skybox 'cd ~/cortex-workshop && ~/.local/bin/uv sync --locked --extra mcp --inexact --python 3.12'
ssh -T skybox 'umask 077 && mkdir ~/cortex-data ~/cortex-lab-data && cd ~/cortex-workshop &&
    .venv/bin/python -m cortex --db ~/cortex-data/sky.db ingest examples/sky.jsonl &&
    .venv/bin/python -m cortex --db ~/cortex-data/sky.db status --project sky --source planner --source builder &&
    .venv/bin/python -m cortex --db ~/cortex-lab-data/brain.db enroll --project sky --source laptop --adapter receiver &&
    test "$(stat -c %a ~/cortex-data)" = 700 && test "$(stat -c %a ~/cortex-data/sky.db)" = 600 &&
    .venv/bin/python -m examples.two_agents'
if ssh -T sky-writer whoami </dev/null >/dev/null 2>&1; then
    echo "Expected the delivery identity to reject a shell command"
    exit 1
fi
.venv/bin/python tests/ssh_reader.py "$lab"

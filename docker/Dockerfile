# The world image: this checkout with the pinned public runtime, Python and Node.
# It runs the runner, the Apps and the simulated user. Build it from the
# repository's root:
#
#     docker build -f docker/Dockerfile -t pale-world .
#     docker build -f docker/Dockerfile --build-arg AGENTS="nanobot hermes-agent" -t pale-world .
#
# The second also installs the whole agents named (docker/agents.sh), for runs
# of a task's image with one of them as the harness; without it none is there.
#
# The docker program is in it as well (no daemon), so that the runner can start
# an agent's harness in a container of its own through the host's daemon
# (docker/README.md, "The harness in a container of its own").
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /pale
COPY . /pale
# The Python environment, the runtime at the commit in runner/runtime.lock.json,
# and a load of every sample task into the real Apps. The only step that needs
# the network. The chmod first: a checkout made with a narrow umask would
# otherwise be readable by root only, in the image as well, and one made with
# a wide one writable by every user, the agent's harness among them.
RUN chmod -R a+rX,go-w /pale && ./setup.sh
# Whole agents, when asked for: each in the home of the user a harness runs as.
ARG AGENTS=""
RUN [ -z "$AGENTS" ] || ./docker/agents.sh $AGENTS

ENV PALE_RUNTIME=/pale/.upstream/runtime \
    PATH=/pale/runner:/pale/user-sim:$PATH
CMD ["bash"]

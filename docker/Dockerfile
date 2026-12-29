# The world image: this checkout with the pinned public runtime, Python and Node.
# It runs the runner, the Apps and the simulated user. Build it from the
# repository's root:
#
#     docker build -f docker/Dockerfile -t pale-world .
#     docker build -f docker/Dockerfile --build-arg AGENTS="nanobot" -t pale-world .
#
# The second also installs the whole agents named (docker/agents.sh), for runs
# of a task's image with one of them as the harness; without it none is there.
# An agent Harbor has itself (hermes, claude-code, ...) is installed by Harbor's
# own class for it when a run starts, or put in the image here for Harbor to
# find (docs/harbor.md):
#
#     docker build -f docker/Dockerfile --build-arg HARBOR_AGENTS="hermes" -t pale-world .
#
# The docker program is in it as well (no daemon), so that the runner can start
# an agent's harness in a container of its own through the host's daemon
# (docker/README.md, "The harness in a container of its own").
FROM node:22-bookworm-slim

# curl and libatomic1 are for the agents Harbor installs in a task's image as it runs (docs/harbor.md):
# their own installers are fetched with curl, and the Node that Hermes Agent's installer brings is
# linked against libatomic, which this slim image has not and Harbor's installer does not add.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv git ca-certificates curl libatomic1 \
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
# Agents of Harbor's own, when asked for and there is a way written to put one in the image
# (docker/harbor-agents.sh): Harbor is then told to skip its own install of it.
ARG HARBOR_AGENTS=""
RUN [ -z "$HARBOR_AGENTS" ] || ./docker/harbor-agents.sh $HARBOR_AGENTS

# A browser, when asked for, for tasks that give the agent a screen (docs/screen.md):
#
#     docker build -f docker/Dockerfile --build-arg SCREEN=1 -t pale-world .
#
# Chromium's own sandbox cannot start in a container without more rights than a run is given, so the
# screen runs it without: the boundary of a run is the container's.
ARG SCREEN=""
RUN [ -z "$SCREEN" ] || (apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-liberation \
 && rm -rf /var/lib/apt/lists/*)
ENV PALE_BROWSER_NO_SANDBOX=1

ENV PALE_RUNTIME=/pale/.upstream/runtime \
    PATH=/pale/runner:/pale/user-sim:$PATH
CMD ["bash"]

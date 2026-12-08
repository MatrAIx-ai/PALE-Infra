# The image the adapter builds: the public runtime, the Messages App and this task's starting records.
# The adapter places pale/ and pale-task/ next to this file before the build.
FROM node:22-bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git sudo \
 && rm -rf /var/lib/apt/lists/*
COPY pale/ /opt/pale/
COPY pale-task/ /opt/pale-task/
ENV PALE_ROOT=/opt/pale PALE_TASK_DIR=/opt/pale-task PALE_STATE_DIR=/var/pale/state
RUN bash /opt/pale-task/install.sh
WORKDIR /workspace

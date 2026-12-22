# The task's environment in Harbor (PALE-Infra, docs/harbor.md): the world
# image with this task in /task, root's alone. tests/ and solution/ are not
# copied; Harbor brings them to the verifier and the oracle.
ARG PALE_WORLD_IMAGE=pale-world
FROM ${PALE_WORLD_IMAGE}
COPY instruction.md task.toml /task/
COPY context /task/context
COPY environment /task/environment
RUN /pale/docker/harbor-task.sh /task

FROM debian:stable-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl iproute2 util-linux shellcheck python3 git openssh-server npm python3-pip

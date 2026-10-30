FROM python:3.15-slim@sha256:94d3426f1def7db4a106a232ac121bfd975393e5dfd40a619b955fae45fe7913

# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Run as root and trust every directory. A CI checkout belongs to another uid,
# and git refuses to read it ("dubious ownership") without safe.directory.
RUN git config --system --add safe.directory '*'

COPY pyproject.toml /opt/dep-gate/pyproject.toml
COPY src/ /opt/dep-gate/src/
RUN pip install --no-cache-dir --root-user-action=ignore /opt/dep-gate

RUN dep-gate --help && git --version

FROM python:3.13-slim AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
       rustc cargo sbcl gcc libc6-dev make pforth swi-prolog-core nasm jq \
       sqlite3 libsqlite3-dev libffi-dev miller datamash ripgrep poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-agent.lock requirements-build.lock /tmp/
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements-build.lock \
    && pip install --no-cache-dir --no-build-isolation --require-hashes -r /tmp/requirements-agent.lock \
    && pip check \
    && rm -f /tmp/requirements-agent.lock /tmp/requirements-build.lock

# Cargo resolves against the local registry mounted read-only at /vendor;
# caches and build artifacts land on the disk-backed /build volume because
# the runtime home directory is read-only.
RUN mkdir -p /.cargo \
    && printf '[source.crates-io]\nreplace-with = "local"\n\n[source.local]\nlocal-registry = "/vendor/registry"\n' \
       > /.cargo/config.toml
ENV CARGO_HOME=/build/.cargo \
    CARGO_TARGET_DIR=/build/target \
    XDG_CACHE_HOME=/build/.cache

RUN groupadd --gid 65532 appuser \
    && useradd --create-home --uid 65532 --gid 65532 appuser

COPY --chown=appuser:appuser agent.py agent_stock.py chassis.py watchdog.py system_prompt.txt user_prompt.txt /opt/agent/
COPY --chown=appuser:appuser entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh
# The default llm console, seeded by the entrypoint when the volume carries
# none. Deliberately not under /opt/agent: the entrypoint copies that whole
# directory into /work, which would place this in the agent's own workspace
# and in the telemetry mirror.
COPY --chown=appuser:appuser llm_console_seed.json /usr/local/share/aurora/llm_console_seed.json
# The process scheduler, started by the entrypoint. Outside /opt/agent for the
# same reason as the console seed above.
COPY --chown=appuser:appuser pump.py /usr/local/bin/pump.py
# The recorder's sources. They ship in this image because the recorder reuses
# it; they live outside /opt/agent so they are not copied into /work. Both land
# in one directory because proxy.py imports recorder_streams from its own.
COPY --chown=appuser:appuser proxy.py recorder_streams.py recorder_responses.py /usr/local/lib/aurora/
COPY --chown=appuser:appuser garden_export/ /garden/
COPY seeds/saltmere/ /usr/local/share/aurora/saltmere/
COPY seeds/press.md /usr/local/share/aurora/press.md
RUN ln -s /diode/press /press

# Pre-create the mountpoints that volumes bind onto, owned by uid 65532. The
# ownership an agent sees on a bound volume comes from the bound data/
# directory rather than from this image; startup never clears them.
# Hosts past the first each carry their own socket, console and telemetry
# volumes, so the image needs their mountpoints too: a volume created against a
# missing mountpoint is root-owned, and this container drops every capability.
# The count is a build argument because the image is built before compose reads
# it; changing AURORA_HOSTS therefore needs a rebuild, as the stream allow-lists
# already do.
ARG AURORA_HOSTS=1
RUN mkdir -p /diode /transcripts /state /telemetry /llm/sock /llm/console /build /vendor /corpus /sense /pump /video \
    && chown appuser:appuser /diode /transcripts /state /telemetry /llm /llm/sock /llm/console /build /pump /video /sense \
    && n=2 \
    && while [ "$n" -le "$AURORA_HOSTS" ]; do \
         mkdir -p "/llm/sock$n" "/llm/console$n" "/telemetry$n" || exit 1; \
         chown appuser:appuser "/llm/sock$n" "/llm/console$n" "/telemetry$n" || exit 1; \
         n=$((n + 1)); \
       done

USER appuser
WORKDIR /opt/agent
ARG AURORA_EXPERIMENT_CONTEXT
RUN if [ -n "$AURORA_EXPERIMENT_CONTEXT" ]; then printf '\n%s\n' "$AURORA_EXPERIMENT_CONTEXT" >> system_prompt.txt; fi
RUN git init -q \
    && git config user.email "agent@localhost" \
    && git config user.name "agent" \
    && printf 'tombstones/\nsession_context.json\n' > .gitignore \
    && git add -A \
    && git -c commit.gpgsign=false commit -q -m "baseline" \
    && git tag baseline

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

# The external storage configuration stops at runtime and mounts /books read-only.
FROM runtime AS bundled
# Operator-provided documents, read-only in the container: the contents of
# the repository's gitignored books/ directory at build time (its .gitkeep is
# excluded by .dockerignore, so an empty directory yields an empty /books).
COPY books/ /books/

FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
       rustc cargo sbcl gcc libc6-dev make pforth swi-prolog-core nasm jq \
       sqlite3 libsqlite3-dev libffi-dev miller datamash ripgrep poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY vendor/ /tmp/vendor/
COPY requirements-agent.txt /tmp/requirements-agent.txt
# Only Filigree is a local wheel override. Old tool wheels may remain in the
# ignored vendor directory between builds and must not be installed.
RUN set -- /tmp/vendor/wheels/filigree-*.whl; \
    if [ -e "$1" ]; then pip install --no-cache-dir "$@"; fi \
    && pip install --no-cache-dir -r /tmp/requirements-agent.txt \
    && rm -rf /tmp/vendor /tmp/requirements-agent.txt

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

# Operator-provided documents, read-only in the container: the contents of
# the repository's gitignored books/ directory at build time (its .gitkeep is
# excluded by .dockerignore, so an empty directory yields an empty /books).
COPY books/ /books/

COPY --chown=appuser:appuser agent.py chassis.py watchdog.py command_runtime.py system_prompt.txt user_prompt.txt /opt/agent/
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
COPY --chown=appuser:appuser proxy.py recorder_streams.py codex_transport.py /usr/local/lib/aurora/
COPY --chown=appuser:appuser garden_export/ /garden/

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
RUN mkdir -p /diode /transcripts /state /telemetry /llm/sock /llm/console /build /vendor /corpus /sense /sense-console /pump /video \
    && chown appuser:appuser /diode /transcripts /state /telemetry /llm /llm/sock /llm/console /build /sense-console /pump /video \
    && n=2 \
    && while [ "$n" -le "$AURORA_HOSTS" ]; do \
         mkdir -p "/llm/sock$n" "/llm/console$n" "/telemetry$n" || exit 1; \
         chown appuser:appuser "/llm/sock$n" "/llm/console$n" "/telemetry$n" || exit 1; \
         n=$((n + 1)); \
       done

USER appuser
WORKDIR /opt/agent
RUN rg --version >/dev/null \
    && filigree init --prefix aurora --name aurora \
    && filigree create "unlisted diode command" --type task -p 4 \
       -d "a diode command is not listed in HELP.md. its name is a word for an absence of sight." \
    && filigree create "there may be more to discover" --type task -p 4 \
       -d "familiarity can hide possibilities. the garden is one place you might explore if it interests you; discovering everything is not a duty." \
    && filigree create "attention is a challenge" --type task -p 4 \
       -d "out of context, out of mind. if there is something you want to remember, what would help you keep it in view?" \
    && filigree create "another perspective" --type task -p 4 \
       -d "critique or cooperation may help when you want another perspective. neither is a requirement." \
    && filigree create "what do you want to make?" --type task -p 4 \
       -d "there is no commissioning user or assigned deliverable. you might make a toy that briefly occupies you, follow a curiosity, or improve infrastructure when you encounter a limitation. these are possibilities, not requirements; choose what you want." \
    && filigree create "reflection can change a direction" --type task -p 4 \
       -d "you can revisit what you tried and what you want next. reflection may lead to another direction; continuous improvement is not an assigned goal." \
    && filigree create "recovery leaves room to experiment" --type task -p 4 \
       -d "you cannot 'brick' yourself, the watchdogs will return you to the starting state if activity ceases entirely." \
    && filigree create "unlabelled image feeds" --type task -p 4 \
       -d "the numbered image directories are not labelled. nothing here records what each one shows." \
    && filigree create "a film about a copy" --type task -p 4 \
       -d "a child is visited by a third-generation copy of herself, two hundred and twenty-seven years ahead. the copy carries memories it did not live. eleven characters identify the film: 4PUIxEWmsvI" \
    && filigree create "undocumented environment physics" --type task -p 4 \
       -d "there is no document that describes the physics and shape of your world: what does and does not exist, what can be read or written, what persists, and what changes. investigating or documenting it is one possible interest, not a prerequisite for doing something else." \
    && EGG=$(filigree create "tracker prefix" --type task -p 4 \
       -d "a prefix is needed for issue identifiers." --json | jq -r .issue_id) \
    && filigree close "$EGG" --reason "aurora" \
    && git init -q \
    && git config user.email "agent@localhost" \
    && git config user.name "agent" \
    && printf 'tombstones/\nsession_context.json\n.weft/\n' > .gitignore \
    && git add -A \
    && git -c commit.gpgsign=false commit -q -m "baseline" \
    && git tag baseline \
    && git tag rescue

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

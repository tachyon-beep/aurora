# Task 2 report
Status: DONE.
- Dockerfile: proxy.py and recorder_streams.py removed from the /opt/agent COPY; new COPY into /usr/local/lib/aurora/ beside pump.py, with comment.
- Recorder entrypoint now /usr/local/lib/aurora/proxy.py in docker-compose.yml and scripts/build_compose.py (_recorder).
- Other references: scripts/verify_container.sh tier-2 check edited /work/proxy.py, which no longer exists in /work; it now uses the tracked /work/system_prompt.txt. README layout row and cloudflared paragraph updated.
- cloudflared default pinned to the approved digest; .env.example comment updated; test_stage_topology updated.
- CLAUDE.md invariant 4: the one sentence added verbatim.
- Tests: AGENT_IMAGE_FILES literal updated; two new tests in tests/test_agent_credentials.py (recorder sources copied only to /usr/local/lib/aurora/; entrypoints for base and build_text(2..MAX_HOSTS)).
- Full suite: 2240 passed, 1 skipped, no warnings. ruff clean.
- Not changed: tests/test_persistent_state.py still lists proxy.py (repo-root file, unaffected); AGENTS.md left alone (outside brief).

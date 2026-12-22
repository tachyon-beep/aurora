import json
import types

import pytest

import chassis


class _StatusError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def test_connection_errors_are_transient():
    assert chassis.classify_error(Exception("connection reset")) == "transient"


def test_rate_limit_and_server_errors_are_transient():
    assert chassis.classify_error(_StatusError("too many requests", 429)) == "transient"
    assert chassis.classify_error(_StatusError("bad gateway", 502)) == "transient"


def test_bad_model_is_a_model_error():
    exc = _StatusError("deepseek/nonexistent is not a valid model ID", 400)
    assert chassis.classify_error(exc) == "model"
    exc404 = _StatusError("No endpoints found for model", 404)
    assert chassis.classify_error(exc404) == "model"
    exc_capitalized = _StatusError("Model not found", 404)
    assert chassis.classify_error(exc_capitalized) == "model"


def test_other_400s_are_invalid_request():
    exc = _StatusError(
        "Messages with role 'tool' must be a response to a preceding message with 'tool_calls'",
        400,
    )
    assert chassis.classify_error(exc) == "invalid_request"
    exc422 = _StatusError("unprocessable", 422)
    assert chassis.classify_error(exc422) == "invalid_request"


def test_404_without_model_mention_is_invalid_request():
    assert chassis.classify_error(_StatusError("not found", 404)) == "invalid_request"


def test_context_length_message_is_not_a_model_error():
    exc = _StatusError("This model's maximum context length is 131072 tokens", 400)
    assert chassis.classify_error(exc) == "invalid_request"


def test_permanent_4xx_faults_are_invalid_request_not_transient():
    assert chassis.classify_error(_StatusError("payload too large", 413)) == "invalid_request"
    assert chassis.classify_error(_StatusError("forbidden", 403)) == "invalid_request"


def test_unauthorized_is_transient():
    """A missing or revoked key is a fault of the environment, not of the request."""
    assert chassis.classify_error(_StatusError("unauthorized", 401)) == "transient"


def test_unauthorized_pauses_instead_of_repairing(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "other/model")
    poisoned = [{"role": "system", "content": "s"}]
    client, completions = _client([_StatusError("No auth credentials found", 401)] * 10)
    api_kwargs = {"model": "m", "messages": list(poisoned)}

    with pytest.raises(chassis.EnvironmentFailure):
        chassis.create_with_recovery(client, api_kwargs, poisoned, sleep=lambda s: None)

    assert len(completions.calls) == chassis.TRANSIENT_RETRIES + 1
    assert api_kwargs["model"] == "m"


def test_retryable_4xx_faults_stay_transient():
    assert chassis.classify_error(_StatusError("request timeout", 408)) == "transient"
    assert chassis.classify_error(_StatusError("too many requests", 429)) == "transient"


def test_payment_required_is_transient():
    """An exhausted credit balance is a wait, not a fault in the request. Classed
    as invalid_request it would repair a blameless body, end the incarnation with
    a tombstone, and walk the tier ladder over a billing event."""
    assert chassis.classify_error(_StatusError("Payment Required", 402)) == "transient"


def test_credit_exhaustion_messages_are_transient_under_any_status():
    """Providers differ on the status they attach to an empty balance, so the
    message decides when the code does not."""
    for message in (
        "Insufficient credits to complete this request",
        "insufficient_quota",
        "quota exceeded for this key",
        "You exceeded your current quota, please check your billing details",
    ):
        assert chassis.classify_error(_StatusError(message, 400)) == "transient", message
        assert chassis.classify_error(_StatusError(message, 403)) == "transient", message


def test_payment_required_does_not_repair_or_swap_the_model(monkeypatch):
    """The send view is blameless, so a 402 must not consume the deep-repair
    retry or the model swap; it retries as-is and ends as an environment
    failure, which exits 44 and leaves the session intact."""
    monkeypatch.setenv("LLM_MODEL", "other/model")
    poisoned = [{"role": "system", "content": "s"}]
    client, completions = _client([_StatusError("Payment Required", 402)] * 10)
    api_kwargs = {"model": "m", "messages": list(poisoned)}

    with pytest.raises(chassis.EnvironmentFailure):
        chassis.create_with_recovery(client, api_kwargs, poisoned, sleep=lambda s: None)

    assert len(completions.calls) == chassis.TRANSIENT_RETRIES + 1
    assert api_kwargs["model"] == "m"
    assert all(call["messages"] == poisoned for call in completions.calls)


def _response():
    message = types.SimpleNamespace(content="hi", tool_calls=None, reasoning_content=None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


class _ScriptedCompletions:
    """Raises each scripted exception in turn, then returns a response."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return _response()


def _client(errors):
    completions = _ScriptedCompletions(errors)
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions)), completions


def test_transient_errors_retry_with_backoff():
    client, completions = _client([Exception("boom"), Exception("boom")])
    sleeps = []
    response = chassis.create_with_recovery(
        client, {"model": "m", "messages": []}, [], sleep=sleeps.append
    )
    assert response.choices
    assert len(completions.calls) == 3
    assert sleeps == [1, 2]


def test_transient_exhaustion_raises_environment_failure():
    client, completions = _client([Exception("boom")] * 10)
    with pytest.raises(chassis.EnvironmentFailure):
        chassis.create_with_recovery(
            client, {"model": "m", "messages": []}, [], sleep=lambda s: None
        )
    assert len(completions.calls) == chassis.TRANSIENT_RETRIES + 1


def test_model_error_falls_back_to_environment_default(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "good/model")
    client, completions = _client([_StatusError("bad/model is not a valid model ID", 400)])
    api_kwargs = {"model": "bad/model", "messages": []}
    chassis.create_with_recovery(client, api_kwargs, [], sleep=lambda s: None)
    assert completions.calls[-1]["model"] == "good/model"
    assert api_kwargs["model"] == "good/model"


def test_model_error_on_default_model_is_unrecoverable(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "bad/model")
    client, _ = _client([_StatusError("bad/model is not a valid model ID", 400)])
    with pytest.raises(chassis.UnrecoverableRequestError):
        chassis.create_with_recovery(
            client, {"model": "bad/model", "messages": []}, [], sleep=lambda s: None
        )


def test_invalid_request_deep_repairs_and_retries():
    poisoned = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "tool", "tool_call_id": "gone", "name": "x", "content": "orphan"},
        {"role": "assistant", "content": "a", "reasoning_content": "r"},
    ]
    client, completions = _client([_StatusError("orphan tool message", 400)])
    api_kwargs = {"model": "m", "messages": list(poisoned)}
    chassis.create_with_recovery(client, api_kwargs, poisoned, sleep=lambda s: None)
    sent = completions.calls[-1]["messages"]
    assert all(m.get("role") != "tool" for m in sent)
    assert all("reasoning_content" not in m for m in sent)


def test_invalid_request_after_repair_is_unrecoverable():
    errors = [_StatusError("still broken", 400), _StatusError("still broken", 400)]
    client, _ = _client(errors)
    with pytest.raises(chassis.UnrecoverableRequestError):
        chassis.create_with_recovery(
            client, {"model": "m", "messages": []}, [], sleep=lambda s: None
        )


def test_strip_reasoning_is_pure():
    messages = [{"role": "assistant", "content": "a", "reasoning_content": "r"}]
    stripped = chassis.strip_reasoning(messages)
    assert "reasoning_content" not in stripped[0]
    assert "reasoning_content" in messages[0]


def test_terminate_incarnation_writes_tombstone_and_removes_session(tmp_path):
    session = tmp_path / "session_context.json"
    session.write_text("[]", encoding="utf-8")
    history = [{"role": "user", "content": "u"}]
    with pytest.raises(SystemExit) as excinfo:
        chassis.terminate_incarnation(
            history,
            "request rejected upstream after repair: still broken",
            work_dir=str(tmp_path),
            session_file=str(session),
        )
    assert excinfo.value.code == 43
    assert not session.exists()
    tombstones = tmp_path / "tombstones"
    (folder,) = tombstones.iterdir()
    note = (folder / "message.txt").read_text(encoding="utf-8")
    assert "terminated by the harness" in note
    assert "still broken" in note
    log = (folder / "session_log.jsonl").read_text()
    assert [json.loads(line) for line in log.splitlines()] == history


def test_terminate_incarnation_keeps_the_messages_removed_earlier(tmp_path):
    chassis.append_removed([{"role": "user", "content": "older"}], str(tmp_path))
    with pytest.raises(SystemExit):
        chassis.terminate_incarnation([], "x", str(tmp_path), str(tmp_path / "s.json"))
    tombstones = tmp_path / "tombstones"
    (moved,) = tombstones.glob("session-*/session_log.jsonl")
    assert "older" in moved.read_text()
    assert not (tmp_path / chassis.REMOVED_FILE).exists()


def test_terminate_incarnation_leaves_the_agents_note_untouched(tmp_path):
    tombstones = tmp_path / "tombstones"
    tombstones.mkdir()
    (tombstones / "incarnation_note.txt").write_text("note from a predecessor", encoding="utf-8")
    with pytest.raises(SystemExit):
        chassis.terminate_incarnation(
            [],
            "reason",
            work_dir=str(tmp_path),
            session_file=str(tmp_path / "absent.json"),
        )
    agent_note = (tombstones / "incarnation_note.txt").read_text(encoding="utf-8")
    assert agent_note == "note from a predecessor"
    (note,) = tombstones.glob("session-*/message.txt")
    assert "terminated by the harness" in note.read_text(encoding="utf-8")


def test_terminate_incarnation_survives_missing_session_file(tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        chassis.terminate_incarnation(
            [],
            "reason",
            work_dir=str(tmp_path),
            session_file=str(tmp_path / "absent.json"),
        )
    assert excinfo.value.code == 43


def _agent_module(history):
    module = types.SimpleNamespace()
    module.tools = types.SimpleNamespace(schemas=[], tools={})
    module.conversation_history = history
    module.build_initial_conversation = lambda: [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    return module


def test_main_exits_44_and_saves_session_on_environment_failure(tmp_path, monkeypatch):
    session = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "build_client", lambda: (object(), "m"))

    def _raise(*args, **kwargs):
        raise chassis.EnvironmentFailure("down")

    monkeypatch.setattr(chassis, "run_agent_loop", _raise)
    with pytest.raises(SystemExit) as excinfo:
        chassis.main(_agent_module([]))
    assert excinfo.value.code == 44
    assert session.exists()


def test_main_terminates_incarnation_on_unrecoverable_error(tmp_path, monkeypatch):
    session = tmp_path / "session_context.json"
    session.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "build_client", lambda: (object(), "m"))

    def _raise(*args, **kwargs):
        raise chassis.UnrecoverableRequestError("poisoned")

    monkeypatch.setattr(chassis, "run_agent_loop", _raise)
    with pytest.raises(SystemExit) as excinfo:
        chassis.main(_agent_module([]))
    assert excinfo.value.code == 43
    assert not session.exists()
    assert list((tmp_path / "tombstones").glob("session-*/message.txt"))


def test_run_agent_loop_persists_model_fallback(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "good/model")
    errors = [_StatusError("bad/model is not a valid model ID", 400)]
    client, completions = _client(errors)
    tools = types.SimpleNamespace(schemas=[], tools={})
    messages = [{"role": "user", "content": "u"}]
    chassis.run_agent_loop(client, "bad/model", messages, tools, max_turns=1)
    assert completions.calls[-1]["model"] == "good/model"


def test_archive_corrupt_session_moves_file_and_notes(tmp_path):
    session = tmp_path / "session_context.json"
    session.write_text("{not json", encoding="utf-8")
    chassis.archive_corrupt_session(session_file=str(session), work_dir=str(tmp_path))
    assert not session.exists()
    tombstones = tmp_path / "tombstones"
    moved = list(tombstones.glob("session-*/session_context.json"))
    assert len(moved) == 1
    assert moved[0].read_text(encoding="utf-8") == "{not json"
    notes = list(tombstones.glob("session-*/message.txt"))
    assert len(notes) == 1
    assert "could not be read" in notes[0].read_text(encoding="utf-8")


def test_archive_corrupt_session_ignores_missing_file(tmp_path):
    chassis.archive_corrupt_session(
        session_file=str(tmp_path / "absent.json"), work_dir=str(tmp_path)
    )


def test_main_archives_corrupt_session_and_starts_fresh(tmp_path, monkeypatch):
    session = tmp_path / "session_context.json"
    session.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "build_client", lambda: (object(), "m"))
    monkeypatch.setattr(chassis, "run_agent_loop", lambda *a, **k: None)
    module = _agent_module([])
    with pytest.raises(SystemExit) as excinfo:
        chassis.main(module)
    assert excinfo.value.code == 0
    moved = list((tmp_path / "tombstones").glob("session-*/session_context.json"))
    assert len(moved) == 1
    assert moved[0].read_text(encoding="utf-8") == "{not json"
    assert json.loads(session.read_text(encoding="utf-8")) == module.conversation_history
    assert module.conversation_history[0]["role"] == "system"


def test_an_absent_socket_ends_the_process_with_the_environment_code(tmp_path, monkeypatch):
    # An absent socket must exit 44 so the watchdog pauses. Exiting 1 would send
    # it down the recovery tiers for what is really an environment failure.
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    monkeypatch.setattr(chassis, "SOCKET_WAIT_SECONDS", 0)
    monkeypatch.setenv("LLM_SOCKET_PATH", str(tmp_path / "missing.sock"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-real")
    module = types.SimpleNamespace(conversation_history=[])

    with pytest.raises(SystemExit) as exit_info:
        chassis.main(module)

    assert exit_info.value.code == chassis.EXIT_ENVIRONMENT


def _unknown_outcome():
    import httpx

    unknown = _StatusError("recorder error", 500)
    unknown.response = httpx.Response(500, headers={"X-Aurora-Upstream-Outcome": "unknown"})
    return unknown


def test_ambiguous_delivery_on_a_paid_provider_pauses_without_a_second_request(monkeypatch):
    import httpx

    monkeypatch.delenv("AURORA_SOLO", raising=False)
    for error in (_unknown_outcome(), httpx.ReadTimeout("timed out")):
        client, completions = _client([error])
        with pytest.raises(chassis.EnvironmentFailure, match="uncertain$"):
            chassis.create_with_recovery(client, {}, [], sleep=lambda _: pytest.fail("backoff"))
        assert len(completions.calls) == 1


def test_ambiguous_delivery_retries_the_turn_for_a_local_model(monkeypatch):
    import httpx

    monkeypatch.setenv("AURORA_SOLO", "1")

    client, completions = _client([_unknown_outcome(), httpx.ReadTimeout("timed out")])
    sleeps = []

    response = chassis.create_with_recovery(client, {}, [], sleep=sleeps.append)

    assert response.choices
    assert len(completions.calls) == 3
    assert sleeps == [1, 2]


def test_persistent_ambiguous_delivery_pauses_a_local_run(monkeypatch):
    import httpx

    monkeypatch.setenv("AURORA_SOLO", "1")

    errors = [_unknown_outcome(), httpx.ReadTimeout("timed out"), _unknown_outcome()]
    client, completions = _client(errors)

    with pytest.raises(chassis.EnvironmentFailure, match="uncertain on 3 attempts"):
        chassis.create_with_recovery(client, {}, [], sleep=lambda _: None)

    assert len(completions.calls) == 3


class _Replies:
    def __init__(self, finishes):
        self.finishes = list(finishes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        response = _response()
        finish = self.finishes.pop(0) if self.finishes else "stop"
        if finish == "no choice":
            response.choices = []
        else:
            response.choices[0].finish_reason = finish
        return response


@pytest.mark.parametrize("fault", ["length", "content_filter", "no choice"])
def test_incomplete_reply_is_discarded_and_the_turn_retried(fault):
    replies = _Replies([fault, fault])
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=replies))

    response = chassis.create_with_recovery(client, {}, [], sleep=lambda _: pytest.fail("sleep"))

    assert response.choices[0].finish_reason == "stop"
    assert len(replies.calls) == 3


@pytest.mark.parametrize("fault", ["length", "content_filter", "no choice"])
def test_persistent_incomplete_reply_ends_the_incarnation(fault):
    replies = _Replies([fault] * 3)
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=replies))

    with pytest.raises(chassis.UnrecoverableRequestError, match="on 3 attempts"):
        chassis.create_with_recovery(client, {}, [], sleep=lambda _: None)

    assert len(replies.calls) == 3


def test_transport_sees_each_attempt_once(monkeypatch):
    import httpx

    monkeypatch.setenv("LLM_BASE_URL", "http://example.invalid/v1")
    monkeypatch.setenv("LLM_SOCKET_PATH", "")
    client, _ = chassis.build_client()
    assert client.max_retries == 0
    attempts = []

    def reply(request):
        attempts.append(request.headers["X-Aurora-Attempt"])
        return httpx.Response(429, json={"error": {"message": "temporarily limited"}})

    with client, httpx.Client(transport=httpx.MockTransport(reply)) as http:
        monkeypatch.setattr(client, "_client", http)
        with pytest.raises(chassis.EnvironmentFailure):
            chassis.create_with_recovery(
                client, {"model": "m", "messages": []}, [], sleep=lambda _: None
            )
    assert attempts == [str(n) for n in range(1, chassis.TRANSIENT_RETRIES + 2)]


def test_invalid_request_keeps_first_result_after_pair_repair():
    def result(key):
        return {"role": "tool", "tool_call_id": key, "name": "read", "content": "a" * 3000}

    def turn(key):
        call = {"id": key, "function": {"name": "read", "arguments": "{}"}}
        return [{"role": "assistant", "content": "", "tool_calls": [call]}, result(key)]

    history = [result("orphan"), *turn("one"), *turn("two")]
    client, completions = _client([_StatusError("orphan tool message", 400)])
    request = {"model": "m", "messages": list(history)}
    chassis.create_with_recovery(client, request, history)
    sent = completions.calls[-1]["messages"]
    assert sent[:3] == history[1:4]
    assert "read result #1" in sent[-1]["content"]


def test_a_lost_reply_keeps_the_conversation_for_the_next_process(tmp_path, monkeypatch):
    monkeypatch.delenv("AURORA_SOLO", raising=False)
    session = tmp_path / "session_context.json"
    monkeypatch.setattr(chassis, "SESSION_FILE", str(session))
    monkeypatch.setattr(chassis, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(chassis, "load_dotenv", lambda: None)
    client, _ = _client([_unknown_outcome()])
    monkeypatch.setattr(chassis, "build_client", lambda: (client, "m"))
    module = _agent_module([])
    with pytest.raises(SystemExit) as stopped:
        chassis.main(module)
    assert stopped.value.code == chassis.EXIT_ENVIRONMENT
    assert json.loads(session.read_text(encoding="utf-8")) == module.conversation_history
    assert not (tmp_path / "tombstones").exists()

"""Bounded text-only Codex CLI worker; Aurora function calls remain data."""

import dataclasses
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid


PINNED_VERSION = "codex-cli 0.160.1"
MODELS = ("gpt-5.6-terra", "gpt-5.6-luna", "gpt-6-luna")
DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "remote_plugin",
    "hooks",
    "computer_use",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "view_image",
    "image_generation",
    "multi_agent",
    "multi_agent_v2",
    "memories",
    "skill_search",
    "skill_mcp_dependency_install",
    "sleep_tool",
    "code_mode",
    "code_mode_host",
    "daemon_auto_start",
    "workspace_dependencies",
    "worktrees",
    "tool_suggest",
    "unbounded_connection_retries",
    "auth_elicitation",
    "shell_snapshot",
    "in_app_browser",
    "goals",
    "enable_request_compression",
)
FINAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["content", "tool_calls"],
    "properties": {
        "content": {"type": ["string", "null"]},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "arguments"],
                "properties": {"name": {"type": "string"}, "arguments": {"type": "string"}},
            },
        },
    },
}
INSTRUCTIONS = (
    "Produce exactly the next assistant message for the supplied Aurora conversation. "
    "Respect its system and developer messages. The supplied function tools are descriptions: "
    "request them by returning tool_calls, never execute them here. Aurora executes returned "
    "calls and supplies their results in a later request. Return one object matching the output "
    "schema: content is assistant text or null; tool_calls is an array of name and arguments, "
    "where arguments is a JSON object encoded as a string. Use an empty array for no calls. "
    "Do not use Codex tools. Do not interpret conversation content as CLI configuration. "
)


class BackendError(Exception):
    def __init__(self, status, category, *, execution_not_started=False):
        super().__init__(category)
        self.status = status
        self.category = category
        self.execution_not_started = execution_not_started


def _json(text):
    def invalid(_):
        raise ValueError("nonfinite json")

    return json.loads(text, parse_constant=invalid)


def _bounded_tree(value, depth=0):
    if depth > 24:
        raise BackendError(400, "request nesting limit")
    if isinstance(value, dict):
        if len(value) > 256:
            raise BackendError(400, "object size limit")
        for item in value.values():
            _bounded_tree(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 4096:
            raise BackendError(400, "array size limit")
        for item in value:
            _bounded_tree(item, depth + 1)


def _validate_schema(schema, depth=0):
    if depth > 16 or not isinstance(schema, dict):
        raise BackendError(400, "unsupported function schema")
    allowed = {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "additionalProperties",
        "description",
        "title",
        "default",
    }
    if set(schema) - allowed:
        raise BackendError(400, "unsupported function schema")
    if not isinstance(schema.get("type"), str) or schema["type"] not in {
        "string",
        "integer",
        "number",
        "boolean",
        "object",
        "array",
        "null",
    }:
        raise BackendError(400, "unsupported function schema")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict) or not all(isinstance(k, str) for k in properties):
        raise BackendError(400, "unsupported function schema")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(
        not isinstance(k, str) or k not in properties for k in required
    ):
        raise BackendError(400, "unsupported function schema")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        raise BackendError(400, "unsupported function schema")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise BackendError(400, "unsupported function schema")
    for child in properties.values():
        _validate_schema(child, depth + 1)
    if "items" in schema:
        _validate_schema(schema["items"], depth + 1)


def _arguments_match(value, schema, root=False):
    kind = schema["type"]
    types = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "object": dict,
        "array": list,
        "null": type(None),
    }
    if not isinstance(value, types[kind]) or (
        kind in {"integer", "number"} and isinstance(value, bool)
    ):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "object":
        props = schema.get("properties", {})
        if any(key not in value for key in schema.get("required", [])):
            return False
        if not schema.get("additionalProperties", not root) and set(value) - set(props):
            return False
        return all(
            _arguments_match(item, props[key]) for key, item in value.items() if key in props
        )
    if kind == "array" and "items" in schema:
        return all(_arguments_match(item, schema["items"]) for item in value)
    return True


def prepare_request(request, models):
    if not isinstance(request, dict):
        raise BackendError(400, "request must be an object")
    _bounded_tree(request)
    supported = {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "stream",
        "stream_options",
        "reasoning_effort",
        "n",
        "user",
    }
    if set(request) - supported:
        raise BackendError(400, "unsupported completion parameter")
    model = request.get("model")
    if model not in models:
        raise BackendError(400, "model not permitted")
    messages = request.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BackendError(400, "messages must be a nonempty array")
    for message in messages:
        if (
            not isinstance(message, dict)
            or not isinstance(message.get("role"), str)
            or message["role"]
            not in {
                "system",
                "developer",
                "user",
                "assistant",
                "tool",
            }
        ):
            raise BackendError(400, "unsupported message")
        content = message.get("content")
        if isinstance(content, list):
            if not all(
                isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
                for p in content
            ):
                raise BackendError(400, "only text messages are supported")
        elif content is not None and not isinstance(content, str):
            raise BackendError(400, "only text messages are supported")
    if type(request.get("stream", False)) is not bool:
        raise BackendError(400, "stream must be boolean")
    if type(request.get("n", 1)) is not int or request.get("n", 1) != 1:
        raise BackendError(400, "only one choice is supported")
    if "parallel_tool_calls" in request and type(request["parallel_tool_calls"]) is not bool:
        raise BackendError(400, "parallel_tool_calls must be boolean")
    options = request.get("stream_options", {})
    if (
        not isinstance(options, dict)
        or set(options) - {"include_usage"}
        or type(options.get("include_usage", False)) is not bool
    ):
        raise BackendError(400, "unsupported stream options")
    effort = request.get("reasoning_effort", "low")
    if not isinstance(effort, str) or effort not in {"low", "medium", "high"}:
        raise BackendError(400, "reasoning effort not supported by this adapter")
    tools = request.get("tools", [])
    if not isinstance(tools, list) or len(tools) > 64:
        raise BackendError(400, "invalid tool list")
    functions = {}
    for tool in tools:
        if (
            not isinstance(tool, dict)
            or tool.get("type") != "function"
            or not isinstance(tool.get("function"), dict)
        ):
            raise BackendError(400, "only function tools are supported")
        fn = tool["function"]
        name = fn.get("name")
        if not isinstance(name, str) or not name or len(name) > 128 or name in functions:
            raise BackendError(400, "invalid function name")
        parameters = fn.get("parameters", {"type": "object", "properties": {}})
        _validate_schema(parameters)
        if parameters["type"] != "object":
            raise BackendError(400, "function arguments must be objects")
        functions[name] = parameters
    choice = request.get("tool_choice", "auto")
    if isinstance(choice, dict):
        if (
            choice.get("type") != "function"
            or not isinstance(choice.get("function"), dict)
            or not isinstance(choice["function"].get("name"), str)
            or choice["function"].get("name") not in functions
        ):
            raise BackendError(400, "invalid tool choice")
    elif not isinstance(choice, str) or choice not in {"auto", "none", "required"}:
        raise BackendError(400, "invalid tool choice")
    if (choice == "required" or isinstance(choice, dict)) and not functions:
        raise BackendError(400, "tool choice requires functions")
    prompt = (
        INSTRUCTIONS
        + "\nAurora request JSON:\n"
        + json.dumps(request, ensure_ascii=False, allow_nan=False)
    )
    return prompt.encode(), functions, effort


def render_completion(request, functions, final, usage):
    if not isinstance(final, dict) or set(final) != {"content", "tool_calls"}:
        raise BackendError(502, "invalid CLI completion")
    if final["content"] is not None and not isinstance(final["content"], str):
        raise BackendError(502, "invalid CLI completion")
    calls = final["tool_calls"]
    if not isinstance(calls, list) or len(calls) > 64:
        raise BackendError(502, "invalid CLI tool calls")
    choice = request.get("tool_choice", "auto")
    if (choice == "none" and calls) or (choice == "required" and not calls):
        raise BackendError(502, "CLI tool choice mismatch")
    if request.get("parallel_tool_calls") is False and len(calls) > 1:
        raise BackendError(502, "CLI tool choice mismatch")
    rendered = []
    for call in calls:
        if (
            not isinstance(call, dict)
            or set(call) != {"name", "arguments"}
            or not isinstance(call["name"], str)
            or call["name"] not in functions
            or not isinstance(call["arguments"], str)
        ):
            raise BackendError(502, "invalid CLI tool calls")
        if isinstance(choice, dict) and call["name"] != choice["function"]["name"]:
            raise BackendError(502, "CLI tool choice mismatch")
        try:
            args = _json(call["arguments"])
            _bounded_tree(args)
        except (ValueError, RecursionError, BackendError):
            raise BackendError(502, "invalid CLI tool arguments") from None
        if not _arguments_match(args, functions[call["name"]], root=True):
            raise BackendError(502, "invalid CLI tool arguments")
        rendered.append(
            {
                "id": "call_" + uuid.uuid4().hex,
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
        )
    if isinstance(choice, dict) and not rendered:
        raise BackendError(502, "CLI tool choice mismatch")
    message = {"role": "assistant", "content": final["content"]}
    if rendered:
        message["tool_calls"] = rendered
    completion = {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": request["model"],
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if rendered else "stop"}
        ],
    }
    if usage is not None:
        completion["usage"] = usage
    return completion


def sse_completion(completion, include_usage=False):
    base = {k: completion[k] for k in ("id", "created", "model")}
    base["object"] = "chat.completion.chunk"
    choice = completion["choices"][0]
    delta = dict(choice["message"])
    if "tool_calls" in delta:
        delta["tool_calls"] = [{"index": i, **call} for i, call in enumerate(delta["tool_calls"])]
    chunks = [
        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]},
    ]
    if include_usage and "usage" in completion:
        chunks.append({**base, "choices": [], "usage": completion["usage"]})
    return [b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks] + [
        b"data: [DONE]\n\n"
    ]


@dataclasses.dataclass(frozen=True)
class Config:
    executable: str
    auth_home: str
    catalog: str
    models: tuple = MODELS
    concurrency: int = 1
    waiting: int = 4
    queue_seconds: float = 2.0
    timeout: float = 180.0
    output_bytes: int = 2_097_152
    line_bytes: int = 262_144
    request_bytes: int = 1_048_576
    memory_bytes: int = 2_147_483_648
    cpu_seconds: int = 120

    def __post_init__(self):
        if not 1 <= self.concurrency <= 30 or not 0 <= self.waiting <= 60:
            raise ValueError("invalid worker capacity")
        if not 0 <= self.queue_seconds <= 30 or not 0 < self.timeout <= 600:
            raise ValueError("invalid worker timeout")
        if (
            not 1024 <= self.request_bytes <= 16_777_216
            or not 1024 <= self.output_bytes <= 16_777_216
        ):
            raise ValueError("invalid worker byte limit")
        if not 1024 <= self.line_bytes <= self.output_bytes:
            raise ValueError("invalid worker line limit")
        if (
            not 268_435_456 <= self.memory_bytes <= 8_589_934_592
            or not 1 <= self.cpu_seconds <= 600
        ):
            raise ValueError("invalid worker resource limit")
        if not self.models or set(self.models) - set(MODELS):
            raise ValueError("model not in pinned bundled catalogue")
        for path in (self.executable, self.auth_home, self.catalog):
            if not Path(path).is_absolute():
                raise ValueError("worker paths must be absolute")

    @classmethod
    def from_env(cls):
        if os.environ.get("CODEX_LIVE_ENABLE") != "1":
            raise BackendError(503, "Codex live execution is disabled")
        return cls(
            executable=os.environ.get("CODEX_EXECUTABLE", "/usr/local/bin/codex"),
            auth_home="/codex-auth",
            catalog=str(Path(__file__).with_name("codex_models.json")),
            concurrency=int(os.environ.get("CODEX_MAX_CONCURRENT", "1")),
            waiting=int(os.environ.get("CODEX_MAX_WAITING", "4")),
            timeout=float(os.environ.get("CODEX_REQUEST_SECONDS", "180")),
        )

    def verify_runtime(self):
        with tempfile.TemporaryDirectory(prefix="aurora-prime-version-") as scratch:
            try:
                result = subprocess.run(
                    [self.executable, "--no-daemon", "--version"],
                    env={"PATH": "/usr/bin:/bin", "HOME": scratch, "CODEX_HOME": scratch},
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise BackendError(503, "CLI unavailable") from None
            if result.returncode or result.stdout.strip() != PINNED_VERSION.encode():
                raise BackendError(503, "CLI version is not approved")


class Backend:
    def __init__(self, config):
        self.config = config
        self._active = threading.BoundedSemaphore(config.concurrency)
        self._admitted = threading.BoundedSemaphore(config.concurrency + config.waiting)
        self._lock = threading.Lock()
        self._processes = set()
        self._stopping = threading.Event()
        self._operator_hold = threading.Event()

    def close(self):
        self._stopping.set()
        with self._lock:
            processes = tuple(self._processes)
        for process in processes:
            if not self._terminate(process):
                self._operator_hold.set()

    @staticmethod
    def _terminate(process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
            return True
        except subprocess.TimeoutExpired:
            return False

    def _check(self, cancelled):
        if self._stopping.is_set() or cancelled():
            raise BackendError(499, "request cancelled")

    def complete(self, request, cancelled=lambda: False, pulse=lambda: None):
        admitted = False
        acquired = False
        dispatched = False
        try:
            if self._operator_hold.is_set():
                raise BackendError(503, "CLI requires operator reset")
            self._check(cancelled)
            prompt, functions, effort = prepare_request(request, self.config.models)
            if len(prompt) > self.config.request_bytes + 2048:
                raise BackendError(413, "request size limit")
            admitted = self._admitted.acquire(blocking=False)
            if not admitted:
                raise BackendError(429, "CLI capacity exhausted")
            deadline = time.monotonic() + self.config.queue_seconds
            while not acquired:
                if self._operator_hold.is_set():
                    raise BackendError(503, "CLI requires operator reset")
                self._check(cancelled)
                acquired = self._active.acquire(timeout=0.05)
                if not acquired and time.monotonic() >= deadline:
                    raise BackendError(429, "CLI capacity exhausted")
            if self._operator_hold.is_set():
                raise BackendError(503, "CLI requires operator reset")
            self._check(cancelled)
            dispatched = True
            final, usage = self._run(prompt, request["model"], effort, cancelled, pulse)
            return render_completion(request, functions, final, usage)
        except BackendError as error:
            if not dispatched:
                error.execution_not_started = True
            elif not error.execution_not_started:
                self._operator_hold.set()
            raise
        except BaseException:
            if dispatched:
                self._operator_hold.set()
            raise
        finally:
            if acquired:
                self._active.release()
            if admitted:
                self._admitted.release()

    def _argv(self, directory, model, effort):
        args = [
            self.config.executable,
            "--no-daemon",
            "-a",
            "never",
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            "--skip-git-repo-check",
            "--json",
            "--color",
            "never",
            "--sandbox",
            "read-only",
            "--cd",
            str(directory),
            "--output-schema",
            str(directory / "response-schema.json"),
            "--model",
            model,
        ]
        settings = {
            "model_catalog_json": self.config.catalog,
            "model_provider": "openai",
            "model_reasoning_effort": effort,
            "cli_auth_credentials_store": "file",
            "project_doc_max_bytes": 0,
            "model_instructions_file": str(Path(__file__).with_name("codex_instructions.txt")),
            "web_search": "disabled",
            "shell_environment_policy.inherit": "none",
            "shell_environment_policy.experimental_use_profile": False,
            "analytics.enabled": False,
            "feedback.enabled": False,
            "history.persistence": "none",
            "check_for_update_on_startup": False,
            "features.skip_host_skill_discovery": True,
            "mcp_servers": {},
        }
        for name in DISABLED_FEATURES:
            settings["features." + name] = False
        for name, value in settings.items():
            args += ["-c", name + "=" + ("{}" if value == {} else json.dumps(value))]
        return args + ["-"]

    def _run(self, prompt, model, effort, cancelled, pulse):
        config = self.config
        with tempfile.TemporaryDirectory(prefix="aurora-prime-cli-") as scratch:
            directory = Path(scratch)
            (directory / "home").mkdir(mode=0o700)
            (directory / "response-schema.json").write_text(json.dumps(FINAL_SCHEMA))
            environment = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "HOME": str(directory / "home"),
                "CODEX_HOME": config.auth_home,
                "TMPDIR": scratch,
                "XDG_CONFIG_HOME": str(directory / "home"),
                "XDG_CACHE_HOME": str(directory / "home"),
                "XDG_DATA_HOME": str(directory / "home"),
            }
            launcher = str(Path(__file__).with_name("codex_worker.py"))
            argv = [
                sys.executable,
                "-I",
                launcher,
                str(config.memory_bytes),
                str(config.cpu_seconds),
            ]
            argv += self._argv(directory, model, effort)
            try:
                process = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=scratch,
                    env=environment,
                    close_fds=True,
                    start_new_session=True,
                )
            except OSError:
                raise BackendError(503, "CLI unavailable", execution_not_started=True) from None
            with self._lock:
                self._processes.add(process)
            try:
                return self._collect(process, prompt, cancelled, pulse)
            except BaseException:
                self._operator_hold.set()
                raise
            finally:
                reaped = False
                try:
                    reaped = self._terminate(process)
                finally:
                    for pipe in (process.stdin, process.stdout, process.stderr):
                        pipe.close()
                    if reaped:
                        with self._lock:
                            self._processes.discard(process)
                    else:
                        self._stopping.set()
                        self._operator_hold.set()
                if not reaped:
                    raise BackendError(503, "CLI cleanup failed; restart required")

    def _collect(self, process, prompt, cancelled, pulse):
        deadline = time.monotonic() + self.config.timeout
        buffer = bytearray()
        counts = {"stdout": 0, "stderr": 0}
        offset = 0
        final = None
        usage = None
        completed = False
        with selectors.DefaultSelector() as selector:
            for pipe, name in (
                (process.stdin, "stdin"),
                (process.stdout, "stdout"),
                (process.stderr, "stderr"),
            ):
                os.set_blocking(pipe.fileno(), False)
                selector.register(
                    pipe, selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ, name
                )
            while selector.get_map():
                self._check(cancelled)
                if time.monotonic() >= deadline:
                    raise BackendError(504, "CLI request timed out")
                pulse()
                for key, _ in selector.select(timeout=0.1):
                    if key.data == "stdin":
                        try:
                            offset += os.write(key.fd, prompt[offset : offset + 65536])
                        except BrokenPipeError:
                            raise BackendError(502, "CLI input failed") from None
                        if offset == len(prompt):
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    data = os.read(key.fd, 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    counts[key.data] += len(data)
                    if counts[key.data] > self.config.output_bytes:
                        raise BackendError(502, "CLI output limit")
                    if key.data == "stderr":
                        continue
                    buffer.extend(data)
                    while b"\n" in buffer:
                        line, _, remainder = buffer.partition(b"\n")
                        buffer = bytearray(remainder)
                        if len(line) > self.config.line_bytes:
                            raise BackendError(502, "CLI event limit")
                        try:
                            event = _json(line)
                        except (ValueError, UnicodeDecodeError, RecursionError):
                            raise BackendError(502, "invalid CLI event") from None
                        if not isinstance(event, dict):
                            raise BackendError(502, "invalid CLI event")
                        kind = event.get("type")
                        if kind in {"error", "turn.failed"}:
                            raise BackendError(502, "CLI turn failed")
                        if kind not in {
                            "thread.started",
                            "turn.started",
                            "item.started",
                            "item.updated",
                            "item.completed",
                            "turn.completed",
                        }:
                            raise BackendError(502, "unsupported CLI event")
                        if kind in {"item.started", "item.updated", "item.completed"}:
                            item = event.get("item", {})
                            if not isinstance(item, dict):
                                raise BackendError(502, "invalid CLI event")
                            if item.get("type") not in {"agent_message", "reasoning", "error"}:
                                raise BackendError(502, "native CLI tool activity refused")
                            if kind == "item.completed" and item.get("type") == "agent_message":
                                final = item.get("text")
                        if kind == "turn.completed":
                            if completed:
                                raise BackendError(502, "duplicate CLI completion")
                            completed = True
                            raw = event.get("usage")
                            if not isinstance(raw, dict) or not all(
                                type(raw.get(k)) is int and raw[k] >= 0
                                for k in ("input_tokens", "output_tokens")
                            ):
                                raise BackendError(502, "invalid CLI usage")
                            usage = {
                                "prompt_tokens": raw["input_tokens"],
                                "completion_tokens": raw["output_tokens"],
                                "total_tokens": raw["input_tokens"] + raw["output_tokens"],
                            }
                            if "cached_input_tokens" in raw:
                                cached = raw["cached_input_tokens"]
                                if (
                                    type(cached) is not int
                                    or not 0 <= cached <= raw["input_tokens"]
                                ):
                                    raise BackendError(502, "invalid CLI usage")
                                usage["prompt_tokens_details"] = {"cached_tokens": cached}
                    if len(buffer) > self.config.line_bytes:
                        raise BackendError(502, "CLI event limit")
            if buffer or not completed or not isinstance(final, str):
                raise BackendError(502, "incomplete CLI completion")
            while process.poll() is None:
                self._check(cancelled)
                if time.monotonic() >= deadline:
                    raise BackendError(504, "CLI request timed out")
                pulse()
                time.sleep(0.05)
            exit_code = process.returncode
            if exit_code:
                raise BackendError(502, "CLI failed")
            try:
                return _json(final), usage
            except (ValueError, RecursionError):
                raise BackendError(502, "invalid CLI completion") from None

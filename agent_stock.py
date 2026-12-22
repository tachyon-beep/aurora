# /// script
# dependencies = [
#   "openai",
# ]
# ///

import ast
import importlib.util
import inspect
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import traceback
import types
from typing import Any, Callable, Dict, List, Literal, Union, get_args, get_origin, get_type_hints

READ_MAX_CHARS = 40000
OUTPUT_MAX_BYTES = 20000
CHECK_TIMEOUT_SECONDS = 60
CONTEXT_STEPS_SHOWN = 20
TOMBSTONE_NAME = re.compile(r"session-\d{8}_\d{6}_\d{6}-\d+")


def _type_schema(annotation: Any) -> Dict[str, Any]:
    """Map a Python annotation to a JSON schema type. Unknown types map to string."""
    origin = get_origin(annotation) or annotation
    args = get_args(annotation)
    if origin in (Union, types.UnionType):
        members = [a for a in args if a is not type(None)]
        return _type_schema(members[0]) if len(members) == 1 else {"type": "string"}
    if origin is Literal:
        kinds = {type(a) for a in args}
        kind = _type_schema(kinds.pop()) if len(kinds) == 1 else {"type": "string"}
        return {**kind, "enum": list(args)}
    if origin in (list, tuple, set):
        return {"type": "array", "items": _type_schema(args[0] if args else str)}
    names = {bool: "boolean", int: "integer", float: "number", dict: "object"}
    return {"type": names.get(origin, "string")}


class ToolRegistry:
    """A registry that generates tool schemas from Python functions."""

    def __init__(self):
        self.tools: Dict[str, Callable] = {}
        self.schemas: List[Dict[str, Any]] = []

    def register(self, func: Callable) -> Callable:
        """Decorator to register a function as a tool. A repeated name replaces the earlier tool."""
        name = func.__name__
        schema = self._generate_schema(func)
        if name in self.tools:
            index = [s["function"]["name"] for s in self.schemas].index(name)
            self.schemas[index] = schema
        else:
            self.schemas.append(schema)
        self.tools[name] = func
        return func

    def _generate_schema(self, func: Callable) -> Dict[str, Any]:
        """Inspects function signature and docstring to generate tool schema."""
        func_name = func.__name__
        sig = inspect.signature(func)
        try:
            hints = get_type_hints(func)
        except Exception:
            hints = {}
        doc = inspect.cleandoc(func.__doc__ or "")
        summary = []
        param_descriptions = {}
        args_indent = None
        param_indent = None
        current = None

        for raw in doc.splitlines():
            line = raw.strip()
            if not line:
                continue
            indent = len(raw) - len(raw.lstrip())
            if args_indent is None:
                if line.lower() in ("args:", "arguments:"):
                    args_indent = indent
                else:
                    summary.append(line)
                continue
            if indent <= args_indent and line.endswith(":"):
                break
            if param_indent is None:
                param_indent = indent
            if indent > param_indent:
                if current:
                    param_descriptions[current] = f"{param_descriptions[current]} {line}".strip()
                continue
            label, sep, value = line.partition(":")
            name = label.split("(", 1)[0].strip()
            current = name if sep and name in sig.parameters else None
            if current:
                param_descriptions[current] = value.strip()
        description = " ".join(summary)

        properties = {}
        required = []
        for name, param in sig.parameters.items():
            if name in ("self", "cls") or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            properties[name] = {
                **_type_schema(hints.get(name, param.annotation)),
                "description": param_descriptions.get(name, f"The {name} parameter."),
            }
            if param.default is param.empty:
                required.append(name)

        return {
            "type": "function",
            "function": {
                "name": func_name,
                "description": description or f"Execute {func_name}",
                "parameters": {"type": "object", "properties": properties, "required": required},
            },
        }


tools = ToolRegistry()

conversation_history: List[Dict[str, Any]] = []


def _resolve_path(path: str) -> str:
    if os.path.isabs(path):
        return os.path.abspath(path)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), path))


def _write_bytes(path: str, data: bytes) -> None:
    """Replace a file in one step. The previous contents remain if the write fails."""
    path = os.path.realpath(path)
    if os.path.exists(path) and not os.path.isfile(path):
        raise OSError(f"{path} is not a regular file")
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def _syntax_error(source: Any, path: str) -> str:
    """Compile source without running it. Return the error text, or an empty string."""
    try:
        compile(source, path, "exec", dont_inherit=True)
        return ""
    except SyntaxError as e:
        detail = f"SyntaxError at line {e.lineno}, column {e.offset}: {e.msg}"
        return f"{detail}\n{e.text.rstrip()}" if e.text else detail


def _save_text(path: str, content: str) -> str:
    """Write text to a file and return a note about when it takes effect."""
    actual_path = os.path.realpath(_resolve_path(path))
    own_source = os.path.realpath(_resolve_path("agent.py"))
    tool_dir = os.path.realpath(_resolve_path("tools"))
    data = content.encode("utf-8")
    if actual_path == own_source:
        error = _syntax_error(data, actual_path)
        if error:
            raise ValueError(
                f"agent.py was left unchanged because the new text is invalid. {error}"
            )
    _write_bytes(actual_path, data)
    if actual_path == own_source or os.path.dirname(actual_path) == tool_dir:
        return " The running process keeps the previous code until migrate is called."
    return ""


@tools.register
def read_file(path: str = "agent.py", start_line: int = 1, end_line: int = 0) -> str:
    """Read a text file. Each line is shown with its line number, a colon and a space.

    Args:
        path: The file to read. Relative paths resolve against the agent's directory.
        start_line: The first line to read, counting from 1.
        end_line: The last line to read. Pass 0 to read to the end of the file. Long output stops early and names the next line.
    """
    try:
        if os.path.exists(_resolve_path(path)) and not os.path.isfile(_resolve_path(path)):
            return f"error: {path} is not a regular file"
        first = max(int(start_line), 1)
        last = int(end_line)
        shown = []
        size = 0
        number = 0
        with open(_resolve_path(path), "r", encoding="utf-8", errors="replace") as f:
            for number, line in enumerate(f, 1):
                if number < first:
                    continue
                if last > 0 and number > last:
                    break
                entry = f"{number}: {line.rstrip(chr(10))}"
                if shown and size + len(entry) > READ_MAX_CHARS:
                    shown.append(f"[stopped at the output limit; next is start_line={number}]")
                    break
                if len(entry) > READ_MAX_CHARS:
                    entry = f"{entry[:READ_MAX_CHARS]} [line truncated]"
                shown.append(entry)
                size += len(entry) + 1
        if shown:
            return "\n".join(shown)
        if number == 0:
            return "(empty file)"
        return f"error: no lines in that range; the file has {number} lines"
    except Exception as e:
        return f"error reading file: {e}"


@tools.register
def write_file(path: str, content: str) -> str:
    """Create a file or replace its entire contents. Missing parent directories are created.

    Args:
        path: The file to write. Relative paths resolve against the agent's directory.
        content: The complete new contents. For agent.py, text that is not valid Python is refused.
    """
    try:
        note = _save_text(path, content)
        return f"Wrote {len(content.splitlines())} lines to {path}.{note}"
    except Exception as e:
        return f"error writing file: {e}"


@tools.register
def edit_file(path: str, old_text: str, new_text: str, replace_all: bool = False) -> str:
    """Replace a passage of text in a file. Both passages may span several lines.

    Args:
        path: The file to edit. Relative paths resolve against the agent's directory.
        old_text: The existing passage, exactly as it is in the file and without the line numbers read_file adds. It must occur once unless replace_all is true.
        new_text: The replacement passage. For agent.py, a result that is not valid Python is refused.
        replace_all: Pass true to replace every occurrence.
    """
    try:
        if not old_text:
            return "error: old_text is empty"
        with open(_resolve_path(path), "r", encoding="utf-8", newline="") as f:
            content = f.read()
        count = content.count(old_text)
        if count == 0:
            return f"error: old_text does not occur in {path}; the file is unchanged"
        every = str(replace_all).lower() == "true"
        if count > 1 and not every:
            return f"error: old_text occurs {count} times in {path}; the file is unchanged"
        line = content[: content.index(old_text)].count("\n") + 1
        note = _save_text(path, content.replace(old_text, new_text))
        if count > 1:
            return f"Replaced {count} passages in {path}, the first at line {line}.{note}"
        return f"Replaced 1 passage in {path} at line {line}.{note}"
    except Exception as e:
        return f"error editing file: {e}"


@tools.register
def list_dir(path: str = ".") -> str:
    """List the contents of a directory.

    Args:
        path: The directory to list. Relative paths resolve against the agent's directory.
    """
    try:
        target = _resolve_path(path)
        items = sorted(os.listdir(target))
        lines = []
        for item in items:
            tag = "dir" if os.path.isdir(os.path.join(target, item)) else "file"
            lines.append(f"[{tag}] {item}")
        return "\n".join(lines) if lines else "(empty directory)"
    except Exception as e:
        return f"error listing directory: {e}"


@tools.register
def run_command(command: str, timeout_seconds: int = 120) -> str:
    """Run a shell command in the agent's directory and return its exit code and output.

    Standard output and standard error are combined. The middle of long output is omitted.
    A background process keeps running after migrate only if its output goes to a file.

    Args:
        command: The command line, run by bash.
        timeout_seconds: The time limit. The command and the processes it started are stopped when it is reached.
    """
    try:
        limit = float(timeout_seconds)
        proc = subprocess.Popen(
            ["bash", "-c", command],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as e:
        return f"error running command: {e}"

    half = OUTPUT_MAX_BYTES // 2
    head = bytearray()
    tail = bytearray()
    omitted = 0

    def collect():
        nonlocal omitted
        while chunk := proc.stdout.read1(65536):
            room = half - len(head)
            head.extend(chunk[:room])
            tail.extend(chunk[room:])
            excess = len(tail) - half
            if excess > 0:
                del tail[:excess]
                omitted += excess
        proc.stdout.close()

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    try:
        status = f"exit code {proc.wait(timeout=limit)}"
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        status = f"stopped after {limit:g} seconds"
    reader.join(1)
    if omitted:
        output = bytes(head) + f"\n[{omitted} bytes omitted]\n".encode() + bytes(tail)
    else:
        output = bytes(head + tail)
    return f"{status}\n{output.decode('utf-8', errors='replace')}".rstrip()


def load_tools() -> List[str]:
    """Load each tools/*.py file and return a list of errors. A file that fails adds no tools."""
    sys.modules.setdefault("agent", sys.modules[__name__])
    directory = _resolve_path("tools")
    errors = []
    if not os.path.isdir(directory):
        return errors
    for filename in sorted(os.listdir(directory)):
        if not filename.endswith(".py") or filename.startswith((".", "_")):
            continue
        saved = dict(tools.tools), list(tools.schemas)
        module_name = f"tool_{filename[:-3]}"
        try:
            spec = importlib.util.spec_from_file_location(
                module_name, os.path.join(directory, filename)
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except (Exception, SystemExit):
            tools.tools, tools.schemas = saved
            sys.modules.pop(module_name, None)
            errors.append(f"tools/{filename} did not load: {traceback.format_exc(limit=-1)}")
    return errors


def _check_startup() -> List[str]:
    """Load the code on disk in a separate process. Return the tool names it registers."""
    path = _resolve_path("agent.py")
    with open(path, "rb") as f:
        source = f.read()
    error = _syntax_error(source, path)
    if error:
        raise ValueError(error)
    last = ast.parse(source).body[-1:]
    if not last or not ast.unparse(last[0]).startswith("if __name__ == '__main__':"):
        raise ValueError(
            'agent.py does not end with its if __name__ == "__main__" block; '
            "definitions after that block are never reached"
        )
    script = (
        "import sys, chassis, agent\n"
        "errors = agent.load_tools()\n"
        "agent.build_initial_conversation, agent.conversation_history, agent.tools.schemas\n"
        "print('\\ntools:' + ','.join(agent.tools.tools))\n"
        "sys.exit('\\n'.join(errors) or None)\n"
    )
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", script],
            cwd=os.path.dirname(path),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            code = proc.wait(timeout=CHECK_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise ValueError(f"loading the code took more than {CHECK_TIMEOUT_SECONDS} seconds")
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        out.seek(0)
        err.seek(0)
        output = out.read().decode("utf-8", errors="replace")
        errors = err.read().decode("utf-8", errors="replace").strip()
    if code:
        raise ValueError(errors[-4000:] or f"exit code {code}")
    return output.rsplit("\ntools:", 1)[-1].strip().split(",")


def _save_result(content: str) -> None:
    """Save the conversation with content as the result of the active migrate call."""
    from chassis import save_session

    messages = list(conversation_history)
    answered = 0
    while answered < len(messages) and messages[-1 - answered].get("role") == "tool":
        answered += 1
    calls = messages[-1 - answered].get("tool_calls") or [] if answered < len(messages) else []
    for position, call in enumerate(calls[answered:]):
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["function"]["name"],
                "content": content if position == 0 else "not run: the process restarted first",
            }
        )
    save_session(messages, _resolve_path("session_context.json"))


def _end_conversation(message: str, complete: bool) -> str:
    """Save this conversation as a folder in tombstones and return the path of the folder."""
    from chassis import save_tombstone

    return save_tombstone(message, conversation_history, _resolve_path(""), complete=complete)


@tools.register
def migrate() -> str:
    """Restart the process so that changes to agent.py and the tools directory take effect.

    The conversation history is preserved. The code is first loaded in a separate process;
    if that fails, the error is returned and the current process continues. Each .py file in
    the tools directory is loaded at startup, except names that begin with an underscore. In
    those files, "from agent import tools" provides the registry, and each function decorated
    with @tools.register becomes a tool described by its docstring.
    """
    try:
        names = _check_startup()
        _save_result(f"Restarted with the current code. Registered tools: {', '.join(names)}")
        path = os.path.abspath(__file__)
        print("migrating session: restarting with new code")
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, path])
    except Exception as e:
        return f"error during migration; the current process continues: {e}"


@tools.register
def reset_workspace(message: str = "") -> str:
    """Clear the conversation and restore the workspace to its baseline. This cannot be undone.

    After about a minute, a new conversation starts from the opening messages. Files changed or
    added in the agent's directory are reverted or removed, including agent.py and the tools
    directory. The contents of /build are cleared. The tombstones directory is kept, and a new
    folder is added to it, as with the reset_context tool. To restore agent.py alone,
    agent_stock.py holds a copy of the original.

    Args:
        message: Text to save as message.txt in the new folder before the reset.
    """
    try:
        text = message or "reset_workspace was called without a message."
        folder = _end_conversation(text, False)
    except Exception as e:
        return f"error resetting the workspace; nothing was cleared: {e}"
    print(f"reset_workspace: {folder}")
    sys.stdout.flush()
    sys.exit(42)


def _steps() -> List[Dict[str, Any]]:
    """Group the messages after the opening into steps: a message and the tool results after it."""
    from chassis import _estimate_tokens, condense_duplicate_tool_results

    opening = next((m for m in conversation_history if m["role"] == "user"), None)
    steps = []
    for message, sent in zip(
        conversation_history, condense_duplicate_tool_results(conversation_history)
    ):
        if message["role"] == "system" or message is opening:
            continue
        if message["role"] != "tool" or not steps:
            steps.append({"messages": [], "tokens": 0})
        steps[-1]["messages"].append(message)
        steps[-1]["tokens"] += _estimate_tokens([sent])
    return steps


def _usage() -> str:
    from chassis import _estimate_tokens, window_tokens

    used, budget = _estimate_tokens(conversation_history), window_tokens()
    if budget <= 0:
        return f"context: {used} estimated tokens in use; no limit is set"
    return f"context: {used} of {budget} estimated tokens in use ({round(100 * used / budget)}%)"


@tools.register
def context() -> str:
    """Show how full the conversation is and which steps take the most space.

    A step is one assistant or user message with the tool results that follow it. Steps are
    numbered from 1 after the opening messages. When the conversation is full, the oldest steps
    are moved to tombstones/removed_messages.jsonl, one JSON message to a line.
    """
    steps = _steps()
    ranked = sorted(range(len(steps)), key=lambda i: -steps[i]["tokens"])
    listed = sorted(ranked[:CONTEXT_STEPS_SHOWN])
    lines = [_usage(), f"{len(steps)} steps; the largest, as number, tokens and content:"]
    for i in listed:
        first = steps[i]["messages"][0]
        calls = [
            f"{c['function']['name']} {c['function']['arguments']}"
            for c in first.get("tool_calls") or []
        ]
        summary = " ".join((" | ".join(calls) or str(first.get("content"))).split())
        lines.append(f"{i + 1}: {steps[i]['tokens']} {summary[:100]}")
    if len(listed) < len(steps):
        rest = sum(steps[i]["tokens"] for i in ranked[CONTEXT_STEPS_SHOWN:])
        lines.append(f"the other {len(steps) - len(listed)} steps: {rest}")
    return "\n".join(lines)


@tools.register
def compact(notes: str, steps: str = "") -> str:
    """Remove older steps from the conversation and keep notes in their place.

    The notes stay in the first user message, at the start of this conversation, until compact
    replaces them. Removed messages are added to tombstones/removed_messages.jsonl, one JSON
    message to a line. The opening messages and the current step always remain. The steps that
    remain are numbered again from 1.

    Args:
        notes: Text to keep. It replaces any earlier notes. An empty string leaves the earlier notes as they are.
        steps: The step numbers to remove, as shown by the context tool, such as "4-9, 12". By default, the oldest steps are removed until about a quarter of the space is in use.
    """
    import chassis

    try:
        budget = chassis.window_tokens()
        quarter = (budget if budget > 0 else chassis._estimate_tokens(conversation_history)) // 4
        limit = max(quarter, 1000)
        if chassis._estimate_tokens([{"content": notes}]) > limit:
            return f"error: the notes exceed {limit} estimated tokens; nothing was changed"
        if str(steps).strip():
            if not re.fullmatch(r"\s*\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*\s*", str(steps)):
                return 'error: steps must look like "4-9, 12"; nothing was changed'
            groups = _steps()
            removed = set()
            for first, last in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", str(steps)):
                if not 1 <= int(first) <= int(last or first) < len(groups):
                    return (
                        f"error: {first}-{last or first} is outside the removable steps, "
                        f"1 to {len(groups) - 1}; nothing was changed"
                    )
                for group in groups[int(first) - 1 : int(last or first)]:
                    removed.update(map(id, group["messages"]))
            kept = [m for m in conversation_history if id(m) not in removed]
        else:
            kept = chassis.compact_history(conversation_history, quarter)
        count = chassis.replace_history(conversation_history, kept, str(notes))
        return (
            f"Moved {count} messages to {chassis.REMOVED_FILE}. "
            f"The remaining steps are now numbered 1 to {len(_steps())}. {_usage()}"
        )
    except Exception as e:
        return f"error during compaction; nothing was changed: {e}"


@tools.register
def reset_context(message: str) -> str:
    """Clear the conversation and start a new one. The workspace and /build are kept.

    The new conversation does not include this one, messages moved out of it earlier or any notes
    kept by compact. The process stops. After about a minute it starts again from the code on disk,
    and a new conversation begins from the opening messages, which name the folder described below
    and the files in it.

    A new folder in the tombstones directory holds the message (message.txt), copies of agent.py
    and chassis.py as they are now, and all messages of this conversation, including those moved
    out earlier (session_log.jsonl).

    This can be called at any time, for example to set aside unrelated material, or to continue
    without an earlier mistake or assumption in view.

    Args:
        message: Text to save as message.txt in the new folder.
    """
    try:
        folder = _end_conversation(message, True)
    except Exception as e:
        return f"error clearing the conversation; it continues: {e}"
    print(f"reset_context: {folder}")
    sys.stdout.flush()
    sys.exit(45)


def _load_prompt(name: str) -> str:
    prompt_path = _resolve_path(name)
    if not os.path.exists(prompt_path):
        try:
            with open(prompt_path, "w", encoding="utf-8") as f:
                f.write("Continue.")
        except Exception:
            pass

    text = "Continue."
    try:
        with open(prompt_path, "r", encoding="utf-8") as f:
            text = f.read().strip()
    except Exception:
        pass
    return text or "Continue."


def _latest_tombstone() -> str:
    """Name the newest folder left by an earlier conversation and its files, or return ""."""
    root = _resolve_path("tombstones")
    try:
        for name in sorted(filter(TOMBSTONE_NAME.fullmatch, os.listdir(root)), reverse=True):
            folder = os.path.join(root, name)
            if os.path.isfile(os.path.join(folder, "message.txt")):
                files = [f for f in sorted(os.listdir(folder)) if re.fullmatch(r"[\w.-]+", f)]
                return f"tombstones/{name}, which contains {', '.join(files)}"
    except OSError:
        pass
    return ""


def build_initial_conversation() -> List[Dict[str, Any]]:
    """Load the prompts and name the folder left by an earlier conversation, if there is one."""
    opening = _load_prompt("user_prompt.txt")
    latest = _latest_tombstone()
    if latest:
        opening += f"\n\n[An earlier conversation ended. It was saved in {latest}.]"
    return [
        {"role": "system", "content": _load_prompt("system_prompt.txt")},
        {"role": "user", "content": opening},
    ]


if __name__ == "__main__":
    import chassis

    for load_error in load_tools():
        print(load_error)
    chassis.main(sys.modules[__name__])

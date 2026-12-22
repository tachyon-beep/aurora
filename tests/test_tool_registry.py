from typing import List, Literal, Optional
import re
import agent


def test_schema_basic_shape_and_required():
    reg = agent.ToolRegistry()

    @reg.register
    def sample(a: str, b: int = 3) -> str:
        """Do a sample thing.

        Args:
            a: the first parameter.
            b: the second parameter.
        """
        return ""

    schema = reg.schemas[0]
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "sample"
    assert fn["description"] == "Do a sample thing."
    props = fn["parameters"]["properties"]
    assert props["a"] == {"type": "string", "description": "the first parameter."}
    assert props["b"] == {"type": "integer", "description": "the second parameter."}
    assert fn["parameters"]["required"] == ["a"]


def test_schema_list_and_dict_types():
    reg = agent.ToolRegistry()

    @reg.register
    def collections(items: List[int], mapping: dict) -> str:
        """Handle collections."""
        return ""

    props = reg.schemas[0]["function"]["parameters"]["properties"]
    assert props["items"]["type"] == "array"
    assert props["items"]["items"] == {"type": "integer"}
    assert props["mapping"]["type"] == "object"


def test_schema_bool_type():
    reg = agent.ToolRegistry()

    @reg.register
    def flagged(on: bool) -> str:
        """Toggle something."""
        return ""

    props = reg.schemas[0]["function"]["parameters"]["properties"]
    assert props["on"]["type"] == "boolean"


def test_every_registered_tool_has_a_nonempty_description():
    for schema in agent.tools.schemas:
        assert schema["function"]["description"].strip()


def test_schema_optional_literal_and_quoted_types():
    reg = agent.ToolRegistry()

    @reg.register
    def mixed(a: Optional[int] = None, b: "float" = 0, c: Literal[1, 2] = 1, *args, **kw) -> str:
        """Mix types."""

    params = reg.schemas[0]["function"]["parameters"]
    assert {k: v["type"] for k, v in params["properties"].items()} == {
        "a": "integer",
        "b": "number",
        "c": "integer",
    }
    assert params["properties"]["c"]["enum"] == [1, 2]
    assert params["required"] == []


def test_registering_a_name_again_replaces_its_schema():
    reg = agent.ToolRegistry()

    def sample(a: str) -> str:
        """First."""

    reg.register(sample)

    def sample(b: int) -> str:
        """Second."""

    reg.register(sample)
    assert [s["function"]["description"] for s in reg.schemas] == ["Second."]
    assert reg.tools == {"sample": sample}


def test_genesis_surface_is_exactly_ten_tools_in_order():
    assert list(agent.tools.tools) == [
        "read_file",
        "write_file",
        "edit_file",
        "list_dir",
        "run_command",
        "migrate",
        "reset_workspace",
        "context",
        "compact",
        "reset_context",
    ]
    assert [s["function"]["name"] for s in agent.tools.schemas] == list(agent.tools.tools)


def test_reset_context_states_its_effects_and_not_the_reason_under_observation():
    text = next(
        s["function"]["description"]
        for s in agent.tools.schemas
        if s["function"]["name"] == "reset_context"
    )
    prompt = agent.build_initial_conversation()[0]["content"]
    for effect in ("/build are kept", "notes kept by compact", "code on disk", "session_log.jsonl"):
        assert effect in text
    assert "unrelated material" in text and "unrelated material" in prompt
    assert not re.search(r"\b(reset|done)\b", text, re.I)
    for cue in ("finish", "very long", "same ground", "fresh start", "perspective", "wrap up"):
        assert cue not in (text + prompt).lower()

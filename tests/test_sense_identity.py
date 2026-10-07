import inspect

import pytest

import sense
import video

SOURCE_IDENTICAL = [
    "_bounded_text",
    "_short",
    "validated_video_id",
    "validated_query",
    "_read_agent_file",
    "_reject_constant",
    "_reject_float",
    "_default_resolver",
    "classify_manifest",
    "_kill_and_reap",
    "run_binary",
]
CONSTANTS = ["REFUSAL_ECHO_MAX", "QUERY_MAX_CHARS", "MANIFEST_HOST_SUFFIXES"]


@pytest.mark.parametrize("name", SOURCE_IDENTICAL)
def test_function_source_matches_video(name):
    assert inspect.getsource(getattr(video, name)) == inspect.getsource(getattr(sense, name))


@pytest.mark.parametrize("name", CONSTANTS)
def test_constant_matches_video(name):
    assert getattr(video, name) == getattr(sense, name)


@pytest.mark.parametrize("name", ["VIDEO_ID_PATTERN", "QUERY_FORBIDDEN"])
def test_pattern_matches_video(name):
    a, b = getattr(video, name), getattr(sense, name)
    assert (a.pattern, a.flags) == (b.pattern, b.flags)

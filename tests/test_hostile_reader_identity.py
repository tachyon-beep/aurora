import ast
import inspect

import pytest

import diode
import pump
import recorder_streams

SHARED_HELPERS = {
    "_read_agent_file": [recorder_streams, diode, pump],
    "_reject_float": [recorder_streams, pump],
}


def _helper_dump(module, name):
    tree = ast.parse(inspect.getsource(module))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.dump(node)
    raise AssertionError(f"{module.__name__} has no {name}")


@pytest.mark.parametrize("name", SHARED_HELPERS)
def test_shared_helper_is_identical_across_modules(name):
    dumps = {module.__name__: _helper_dump(module, name) for module in SHARED_HELPERS[name]}
    assert len(set(dumps.values())) == 1, sorted(dumps)

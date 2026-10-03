import ast
import inspect

import diode
import pump
import recorder_streams
import video

MODULES = [recorder_streams, diode, pump, video]


def _helper_dump(module):
    tree = ast.parse(inspect.getsource(module))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_read_agent_file":
            return ast.dump(node)
    raise AssertionError(f"{module.__name__} has no _read_agent_file")


def test_read_agent_file_is_identical_across_modules():
    dumps = {module.__name__: _helper_dump(module) for module in MODULES}
    assert len(set(dumps.values())) == 1, sorted(dumps)

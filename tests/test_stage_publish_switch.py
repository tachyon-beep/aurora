import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import build_compose  # noqa: E402
import compose_text  # noqa: E402

OFF_VALUES = ["0", "false", "off", "no", "OFF", "False", " No ", "\tfalse\n"]
ON_VALUES = [None, "1", "true", "on", "yes", "", "anything"]


def test_base_slot_publication_flag_goes_only_to_the_observer():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    services = compose_text.services(text)
    key = "HOST1_STAGE_PUBLISH_BLOG"
    assert (
        services["observer"]["environment"][key]
        == "${HOST1_STAGE_PUBLISH_BLOG:-${STAGE_PUBLISH_BLOG:-1}}"
    )
    assert not any(
        key in row.get("environment", {}) for name, row in services.items() if name != "observer"
    )


def test_generated_observer_receives_per_slot_publication_switches():
    services = compose_text.services(build_compose.build_text(3))
    for n in (2, 3):
        key = f"HOST{n}_STAGE_PUBLISH_BLOG"
        assert services["observer"]["environment"][key] == (
            f"${{HOST{n}_STAGE_PUBLISH_BLOG:-${{STAGE_PUBLISH_BLOG:-1}}}}"
        )
        assert key not in services[f"recorder_{n}"]["environment"]

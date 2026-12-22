"""Generate one operator-requested Astra life review, independent of the web server."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from aurora_history.sources import DirectorySource, SourceUnavailable
from review import editions, model
from review.evidence import host_window
from scripts.prepare_observer import secret_directory, source_path


def generate(snapshot, key_file=None):
    fleet = json.loads((snapshot / "fleet.json").read_bytes())
    cutoff = fleet["captured_at"]
    agents = sorted(row["agent"] for row in fleet["agents"])
    if (
        not agents
        or len(agents) > 20
        or len(set(agents)) != len(agents)
        or not all(type(n) is int and 1 <= n <= 20 for n in agents)
    ):
        raise ValueError("Invalid agent roster in snapshot")

    def collect(agent):
        for attempt in range(2):
            try:
                root = snapshot / f"agent-{agent}"
                source = DirectorySource(root / "transcripts", root / "telemetry")
                return host_window(source, agent, cutoff, len(agents))
            except (RuntimeError, SourceUnavailable):
                if attempt:
                    return {
                        "agent": agent,
                        "lives": [],
                        "coverage_notes": ["This agent's evidence was unavailable at the cutoff."],
                    }

    with ThreadPoolExecutor(max_workers=4) as pool:
        windows = list(pool.map(collect, agents))
    if not any(life["turns"] for w in windows for life in w["lives"]):
        raise ValueError("No recorded turns")
    if key_file is None:
        key_file = secret_directory(source_path()) / "review_key"
    key = key_file.read_text().strip()
    if not key:
        raise ValueError("Missing review credential")
    return model.compose_report(windows, key, cutoff)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.snapshot is not None:
        fleet = json.loads((args.snapshot / "fleet.json").read_bytes())
        key = editions.edition_id({"cutoff": fleet["captured_at"]})
        if key in editions.read(args.output)["editions"]:
            parser.error("This snapshot already has an edition. Use a different --output to rerun.")
    report = generate(args.snapshot, args.key_file)
    editions.publish(args.output, report)


if __name__ == "__main__":
    main()

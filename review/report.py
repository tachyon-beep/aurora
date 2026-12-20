"""Generate one operator-requested Astra life review, independent of the web server."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from aurora_history.sources import ConsoleSource, DirectorySource, SourceUnavailable
from review import editions, model
from review.evidence import host_window
from scripts import overview


def generate(snapshot=None):
    if snapshot is None:
        cutoff = time.time()
        agents = range(1, overview.host_count() + 1)
    else:
        fleet = json.loads((snapshot / "fleet.json").read_bytes())
        cutoff = fleet["captured_at"]
        agents = sorted(row["agent"] for row in fleet["agents"])
        if (
            not agents
            or len(set(agents)) != len(agents)
            or not all(type(n) is int and n > 0 for n in agents)
        ):
            raise ValueError("Invalid agent roster in snapshot")

    def collect(agent):
        for attempt in range(2):
            try:
                if snapshot is None:
                    source = ConsoleSource(
                        overview.console_port(agent), overview.console_token(agent)
                    )
                else:
                    root = snapshot / f"agent-{agent}"
                    source = DirectorySource(root / "transcripts", root / "telemetry")
                return host_window(source, agent, cutoff)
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
    key = overview._env("LLM_API_KEY")
    if not key:
        raise ValueError("Missing operator API credential")
    report = model.review(windows, key)
    coverage = {
        w["agent"]: [
            {k: life[k] for k in ("number", "turns", "status")} | {"sampled": len(life["sample"])}
            for life in w["lives"]
        ]
        for w in windows
    }
    notes = {w["agent"]: w["coverage_notes"] for w in windows}
    samples = {
        w["agent"]: {row["at"] for life in w["lives"] for row in life["sample"]} for w in windows
    }
    for agent in report["agents"]:
        if agent["evidence_at"] not in samples[agent["agent"]]:
            agent["evidence_at"] = None
        agent["lives"] = coverage[agent["agent"]]
        agent["coverage_notes"] = notes[agent["agent"]]
        agent["stage_port"] = overview.stream_port(agent["agent"])
    report["agents"].sort(key=lambda a: a["agent"])
    return report | {"cutoff": cutoff, "model": model.MODEL, "effort": model.EFFORT}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.snapshot is not None:
        fleet = json.loads((args.snapshot / "fleet.json").read_bytes())
        key = editions.edition_id({"cutoff": fleet["captured_at"]})
        if key in editions.read(args.output)["editions"]:
            parser.error("This snapshot already has an edition. Use a different --output to rerun.")
    report = generate(args.snapshot)
    editions.publish(args.output, report)


if __name__ == "__main__":
    main()

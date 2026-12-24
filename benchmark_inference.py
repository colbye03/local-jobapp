#!/usr/bin/env python3
"""Compare the persistent local model server with the one-shot process on real saved review prompts.

Usage: python benchmark_inference.py [--jobs 3] [--rounds 2]
Only the prompt hash, timings and whether the two paths agree are printed; no job text is shown.
"""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import time

import local_inference
import model_review

ROOT = Path(__file__).resolve().parent


def sample_jobs(count):
    report = json.loads((ROOT / "latest-search.json").read_text(encoding="utf-8"))
    jobs = [job for job in report.get("jobs", []) if str(job.get("description") or "").strip()]
    return jobs[:count]


def timed(function):
    started = time.perf_counter()
    text, metrics = function()
    return time.perf_counter() - started, text, metrics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args(argv)
    params = local_inference.profiles()["review"]
    state = local_inference.server_state()
    print(f"server state: {state}")
    rows = {"server": [], "one-shot": []}
    agree = []
    for job in sample_jobs(args.jobs):
        prompt = model_review.make_prompt(job)
        label = hashlib.sha256(prompt.encode()).hexdigest()[:10]
        outputs = {}
        for round_number in range(args.rounds):
            if state == "ready":
                seconds, text, metrics = timed(lambda: local_inference._server_complete(
                    prompt, model_review.SCHEMA, params, 240))
                rows["server"].append((seconds, metrics.get("ttft_ms"), metrics.get("tokens_per_second")))
                outputs["server"] = text
            seconds, text, _ = timed(lambda: local_inference._subprocess_complete(
                prompt, model_review.SCHEMA, params, 240, ROOT))
            rows["one-shot"].append((seconds, None, None))
            outputs["one-shot"] = text
        agree.append(outputs.get("server") == outputs.get("one-shot"))
        print(f"prompt {label}: {len(prompt)} chars; identical output across paths: {agree[-1]}")
    for name, values in rows.items():
        if not values:
            continue
        seconds = [value[0] for value in values]
        speeds = [value[2] for value in values if value[2]]
        ttft = [value[1] for value in values if value[1]]
        print(f"{name:9} n={len(seconds)} mean={statistics.mean(seconds):.1f}s min={min(seconds):.1f}s "
              f"max={max(seconds):.1f}s"
              + (f" tok/s={statistics.mean(speeds):.1f}" if speeds else "")
              + (f" prompt_eval={statistics.mean(ttft) / 1000:.1f}s" if ttft else ""))
    return 0 if all(agree) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Compare local models on synthetic job-search prompts without changing the app."""

import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import time

import model_review

MODELS = {
    "3B": model_review.MODEL,
    "7B": model_review.HOME / "local-llm-benchmark" / "models"
          / "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf",
}
PROMPTS = [
    ("job evidence", "An employer says this role is remote only in California and New York, "
     "or onsite in Dallas, Texas. Annual base salary is $165,000–$215,000. "
     "A candidate requires Texas remote and a base salary of at least $170,000. "
     "In two sentences, explain whether the posting proves remote eligibility for Texas "
     "and whether its entire salary range meets the minimum. Use only these facts."),
    ("résumé truthfulness", "Verified résumé facts: designed Azure data pipelines and "
     "used Python. The job asks for Databricks certification and five years of AWS. "
     "In two sentences, identify what can be stated and what needs verification. "
     "Do not invent qualifications."),
]


def main():
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = str(model_review.LIBRARY) + ":" + env.get("LD_LIBRARY_PATH", "")
    fd = os.open(model_review.MODEL_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for label, model in MODELS.items():
            if not model.is_file():
                raise FileNotFoundError(f"{label} model is missing.")
            for case, prompt in PROMPTS:
                wrapped = ("<|im_start|>system\nAnswer accurately and concisely. "
                           "Do not invent facts.<|im_end|>\n<|im_start|>user\n"
                           + prompt + "<|im_end|>\n<|im_start|>assistant\n")
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as file:
                    file.write(wrapped)
                    file.flush()
                    command = [
                        "/usr/bin/time", "-f", "PEAK_RSS_KB=%M",
                        "nice", "-n", "10", str(model_review.RUNTIME), "-m", str(model),
                        "--offline", "--no-conversation", "--no-display-prompt",
                        "-t", "2", "-c", "4096", "-n", "160", "--temp", "0.1",
                        "--seed", "42", "-ngl", "0", "-f", file.name,
                    ]
                    start = time.monotonic()
                    result = subprocess.run(command, capture_output=True, text=True,
                                            timeout=240, env=env)
                print(f"\n{label} / {case} / elapsed={time.monotonic() - start:.1f}s"
                      f" / exit={result.returncode}", flush=True)
                print(result.stdout.strip(), flush=True)
                for line in result.stderr.splitlines():
                    if "tokens per second" in line or "PEAK_RSS_KB" in line:
                        print(line.strip(), flush=True)
                if result.returncode:
                    raise RuntimeError(f"{label} benchmark failed.")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()

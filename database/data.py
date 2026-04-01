import json
import random
from pathlib import Path

root = Path("/root/lcx/database/problems")
train_out = root / "train.jsonl"
val_out = root / "val.jsonl"

system_prompt = (
    "You are a teaching assistant for a control systems course. "
    "Provide clear, step-by-step solutions using standard control theory terminology. "
    "State assumptions when needed, show key derivations, and highlight the final result "
    "and teaching points clearly."
)

samples = []

for problem_dir in sorted(root.glob("problem_*")):
    problem_md = problem_dir / "problem.md"
    solution_md = problem_dir / "solution.md"

    if not problem_md.exists() or not solution_md.exists():
        continue

    problem_text = problem_md.read_text(encoding="utf-8").strip()
    solution_text = solution_md.read_text(encoding="utf-8").strip()

    if not problem_text or not solution_text:
        continue

    samples.append({
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": problem_text},
            {"role": "assistant", "content": solution_text},
        ]
    })

random.seed(42)
random.shuffle(samples)

val_size = max(1, int(len(samples) * 0.2)) if len(samples) > 1 else 0
val_samples = samples[:val_size]
train_samples = samples[val_size:]

with train_out.open("w", encoding="utf-8") as f:
    for s in train_samples:
        f.write(json.dumps(s, ensure_ascii=False) + "\n")

with val_out.open("w", encoding="utf-8") as f:
    for s in val_samples:
        f.write(json.dumps(s, ensure_ascii=False) + "\n")

print(f"train: {len(train_samples)}, val: {len(val_samples)}")
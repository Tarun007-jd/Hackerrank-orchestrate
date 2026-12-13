import os
import glob
from pathlib import Path

repo = Path("E:/Orchestrate/hackerrank-orchestrate-december26")

# Step 1: Remove stale scratch files at repo root
print("=== Step 1: Remove stale scratch files ===")

# Remove at repo root
patterns = ["solution*.py", "test_criteria*.py", "test_output*.txt", "test_select.py", "trace_case01.py"]
for pattern in patterns:
    for f in glob.glob(str(repo / pattern)):
        print(f"  Removing: {f}")
        os.remove(f)

# Remove submission-stage directory
submission_dir = repo / "submission-stage"
if submission_dir.is_dir():
    print(f"  Removing: {submission_dir}")
    import shutil
    shutil.rmtree(submission_dir)

# Remove debug scripts inside code/
code_dir = repo / "code"
debug_patterns = ["debug_*.py", "debug_output.txt", "test_output*.txt", "test_run.txt", "verifier_results.txt"]
for pattern in debug_patterns:
    for f in glob.glob(str(code_dir / pattern)):
        print(f"  Removing: {f}")
        os.remove(f)

# Remove code/output.csv
code_output = code_dir / "output.csv"
if code_output.is_file():
    print(f"  Removing: {code_output}")
    os.remove(code_output)

# Delete old deterministic-only evaluation files
eval_dir = code_dir / "evaluation"
old_eval_md = eval_dir / "evaluation.md"
old_usage_md = eval_dir / "usage_report.md"
if old_eval_md.is_file():
    print(f"  Removing: {old_eval_md}")
    os.remove(old_eval_md)
if old_usage_md.is_file():
    print(f"  Removing: {old_usage_md}")
    os.remove(old_usage_md)

# Also remove output.csv at repo root if it exists
repo_output = repo / "output.csv"
if repo_output.is_file():
    print(f"  Removing: {repo_output}")
    os.remove(repo_output)

print("Step 1 complete: Stale files removed")

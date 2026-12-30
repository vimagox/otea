"""The after-brief hook: one command an instance runs after each brief it writes.

    [after_brief]
    command = ["{python}", "scripts/export.py"]
    timeout = 300

The command is a list run without a shell, in the watch folder, with the brief's path
appended as its last argument. "{python}" stands for the Python that runs Otea.
"""
import subprocess
import sys

TIMEOUT = 300


def after_brief(cfg, run, brief_path):
    spec = cfg.get("after_brief")
    if not spec or not spec.get("command"):
        return None
    cmd = [sys.executable if a == "{python}" else a for a in spec["command"]] + [str(brief_path)]
    try:
        proc = subprocess.run(cmd, cwd=cfg["root"], capture_output=True, text=True,
                              timeout=spec.get("timeout", TIMEOUT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        run.problem(f"after_brief: {exc}")
        print(f"after_brief: failed ({exc})")
        return None
    for stream in (proc.stdout, proc.stderr):
        if stream.strip():
            print(stream.rstrip())
    if proc.returncode != 0:
        run.problem(f"after_brief: exit status {proc.returncode}")
        print(f"after_brief: failed with exit status {proc.returncode}")
    run.count(after_brief_status=proc.returncode)
    return proc.returncode

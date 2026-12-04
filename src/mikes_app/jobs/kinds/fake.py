"""Test and UI job: ``steps`` progress events ``interval`` seconds apart; raises at step ``fail_at``.

``spawn_child: true`` starts a long ``sleep`` subprocess first (reported in a ``child`` event) so tests can check
that killing a job also kills its children.
"""

import subprocess
import time


def run(ctx):
    p = ctx.params
    steps = int(p.get("steps", 10))
    interval = float(p.get("interval", 0.2))
    fail_at = p.get("fail_at")
    child = None
    if p.get("spawn_child"):
        child = subprocess.Popen(["sleep", "600"])
        ctx.emit({"type": "child", "pid": child.pid})
    try:
        done = 0
        for k in range(steps):
            if ctx.should_stop():
                ctx.log(f"stop requested after {done} steps")
                break
            if fail_at is not None and k == int(fail_at):
                raise RuntimeError(f"fake failure at step {k}")
            time.sleep(interval)
            done += 1
            ctx.emit({"type": "progress", "fraction": done / steps, "message": f"step {done} of {steps}"})
        return {"steps_done": done}
    finally:
        if child:
            child.kill()
            child.wait()

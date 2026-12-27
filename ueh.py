"""ueh - helpers available inside scripts run by `ue run` (import ueh).

Runs inside the Unreal Editor's Python. Keeps the boilerplate every script needs (load the level, find actors, save,
tick loops that always end the editor) in one place so scripts stay short and cannot hang silently.
"""
import json
import os
import re
import time

import unreal

_CFG = None


def cfg():
    global _CFG
    if _CFG is None:
        p = os.environ.get("UE_CLI_CFG")
        _CFG = json.load(open(p, encoding="utf-8")) if p and os.path.exists(p) else {"mode": "live", "result": None}
    return _CFG


def mode():
    return cfg().get("mode", "live")


def world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def load_level(path):
    """Load a level (and every World Partition actor) unless it is already the current one. Returns the world."""
    w = world()
    if w is not None and (w.get_path_name().split(".")[0] == path or w.get_name() == path.rsplit("/", 1)[-1]):
        return w
    w = unreal.EditorLoadingAndSavingUtils.load_map(path)
    load_all_wp_actors()
    return w


def load_all_wp_actors():
    try:
        unreal.WorldPartitionBlueprintLibrary.load_actors([d.guid for d in unreal.WorldPartitionBlueprintLibrary.get_actor_descs()])
    except Exception:
        pass


def actors(cls=None, label=None):
    """Level actors whose class name matches `cls` and label matches `label` (regular expressions, case-insensitive)."""
    rc = re.compile(cls, re.I) if cls else None
    rl = re.compile(label, re.I) if label else None
    out = []
    for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
        if rc and not rc.search(a.get_class().get_name()):
            continue
        if rl and not rl.search(a.get_actor_label()):
            continue
        out.append(a)
    return out


def save_dirty():
    return unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)


def finish(ok=True, msg="", error=None, **extra):
    """End the run. Records the outcome for the CLI and, outside live mode, quits the editor."""
    c = cfg()
    if c.get("result"):
        try:
            res = json.load(open(c["result"], encoding="utf-8")) if os.path.exists(c["result"]) else {}
        except Exception:
            res = {}
        res.update({"final": True, "ok": bool(ok) and not error, "msg": msg, "final_error": error})
        res.update(extra)
        json.dump(res, open(c["result"], "w", encoding="utf-8"))
    if mode() != "live":
        unreal.SystemLibrary.quit_editor()


def on_tick(fn, max_ticks=100000, warmup=0):
    """Call fn(n) every editor tick (n counts from 1). fn returns True when done; an exception ends the run with its traceback.
    Always ends the editor after `max_ticks` ticks, so a bad script cannot hang. Use for rendering / PCG / landscape work."""
    import traceback
    st = {"n": 0}

    def _tick(dt):
        st["n"] += 1
        if st["n"] <= warmup:
            return
        try:
            if fn(st["n"] - warmup) or st["n"] >= max_ticks:
                unreal.unregister_slate_post_tick_callback(h)
                finish(ok=st["n"] < max_ticks, msg="done" if st["n"] < max_ticks else "max_ticks reached")
        except Exception:
            unreal.unregister_slate_post_tick_callback(h)
            finish(ok=False, error=traceback.format_exc())

    h = unreal.register_slate_post_tick_callback(_tick)
    return h

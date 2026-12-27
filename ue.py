#!/usr/bin/env python3
"""ue - drive Unreal Engine from the command line, reliably.

  ue status                       editor processes, live connection, current map
  ue run SCRIPT.py [--mode M]     run a Python script in the editor (live | headless | ticking | gpu | auto)
  ue eval "python code"           one-liner, same modes
  ue actors [--cls RE] [--label RE]   list level actors
  ue save                         save dirty packages in the open editor
  ue log [--errors] [-n N] [--grep RE]  filtered tail of the editor log
  ue open [MAP] [--wait]          start the editor (detached) and wait until it answers
  ue kill-stale                   kill editors this tool or old scripts left running (never the user's editor)
  ue pie start|stop|status        Play In Editor (start/stop wait for the game world; --no-wait)
  ue con "cmd; cmd"               console commands in the PIE world (else the editor world)
  ue shot OUT.png [--wait S] [--ui]  screenshot of the active viewport (the PIE view while playing; --ui keeps Slate widgets, PIE only)
  ue cam [X Y [Z]] [--ground H] [--pitch P] [--yaw Y]   print / move the editor viewport camera
  ue perf [--frames N]            frame, thread and GPU-pass times + memory over N frames (CSV profiler)
  ue test FILTER                  automation tests in a separate headless process (works while the editor is open)
  ue close [--stop-pie] [--save|--discard]   close the editor safely: refuses while PIE runs or packages are unsaved
  ue build [--restart] [--open [MAP]]        UBT build of the editor target; --restart closes, builds, reopens on the same map
  ue niagara inspect NS_PATH [--json] [--emitter E] [--all-inputs]   emitters, stacks (modules + input values), renderers, user params
  ue niagara build SPEC.json [--dry-run] [--no-save]   create/update a Niagara system from a JSON spec; compile, save, report stack issues
  ue fab search Q [--free] [--type T] [--format F]   Fab marketplace search (needs the editor's Fab login)
  ue fab info UID · ue fab library · ue fab add UID [--format F] [--dry-run]   details, owned items, install via the Fab plugin
  ue fab status · ue fab login · ue fab setup           helper plugin / login checks; setup copies plugin/UECliFab into the project

Modes:  live      the user's OPEN editor via Python Remote Execution (no restart, instant, edits the open map in memory)
        headless  UnrealEditor-Cmd commandlet, no rendering (asset/map writes; editor must be closed)
        gpu       commandlet with GPU (render targets, captures); editor must be closed
        ticking   full offscreen editor with frame ticks (PCG, landscape import); script must call ueh.finish()/ueh.on_tick(); editor must be closed
        auto      live if the user's editor is open, else headless
Every run goes through a wrapper: tracebacks are captured, output is trimmed, hung processes are killed on timeout,
and the exit code says what happened (0 ok, 1 script error, 2 no editor, 3 timeout, 4 refused).
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import uuid

def _cfg():
    try:
        return json.loads((pathlib.Path.home() / ".ue-cli" / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _find_uproject():
    """UE_PROJECT env > nearest .uproject at or above the current directory > ~/.ue-cli/config.json "project"."""
    if os.environ.get("UE_PROJECT"):
        return pathlib.Path(os.environ["UE_PROJECT"])
    d = pathlib.Path.cwd().resolve()
    for p in [d, *d.parents]:
        hit = sorted(p.glob("*.uproject"))
        if hit:
            return hit[0]
    return pathlib.Path(_cfg().get("project") or "")  # "" = none found: main() refuses


ENGINE = pathlib.Path(os.environ.get("UE_ROOT") or _cfg().get("engine") or "C:/Program Files/Epic Games/UE_5.8")
PROJECT = _find_uproject()
DEFAULT_MAP = os.environ.get("UE_MAP") or _cfg().get("map")  # None = the project's own default map
HOME = pathlib.Path(os.environ.get("UE_CLI_HOME", str(pathlib.Path.home() / ".ue-cli")))
RUNS = HOME / "runs"
HERE = pathlib.Path(__file__).resolve().parent
SYS32 = pathlib.Path(os.environ.get("SystemRoot") or "C:/Windows") / "System32"  # full paths: a bare name would run an .exe planted in the current folder
PYREMOTE = ENGINE / "Engine/Plugins/Experimental/PythonScriptPlugin/Content/Python"
EXE = ENGINE / "Engine/Binaries/Win64/UnrealEditor.exe"
EXE_CMD = ENGINE / "Engine/Binaries/Win64/UnrealEditor-Cmd.exe"
LOG = PROJECT.parent / "Saved/Logs" / (PROJECT.stem + ".log")

OK, SCRIPT_ERROR, NO_EDITOR, TIMEOUT, REFUSED = 0, 1, 2, 3, 4


# ---------------------------------------------------------------- processes
def editors():
    """All Unreal editor processes with a kind: user (a normal interactive editor), ours (started by ue), stale (offscreen/commandlet leftovers)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'UnrealEditor%'\" | "
          "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress")
    try:
        out = subprocess.run([str(SYS32 / "WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return []
    if not out:
        return []
    data = json.loads(out)
    data = data if isinstance(data, list) else [data]
    res = []
    for p in data:
        cmd = p.get("CommandLine") or ""
        if ".ue-cli" in cmd.replace("\\", "/"):
            kind = "ours"
        elif "-RenderOffscreen" in cmd or "-run=pythonscript" in cmd or "-ExecCmds" in cmd:
            kind = "stale"
        else:
            kind = "user"
        res.append({"pid": p["ProcessId"], "name": p["Name"], "kind": kind, "cmd": cmd})
    return res


def kill(pid):
    subprocess.run([str(SYS32 / "taskkill.exe"), "/F", "/T", "/PID", str(pid)], capture_output=True)


# ---------------------------------------------------------------- live connection
class Live:
    # Opening the command socket fails now and then while the editor is busy (a long PCG generate, an import):
    # "Remote party failed to attempt the command socket connection!". Nothing has run at that point, so it is
    # retried with a fresh discovery; a failure after the command was sent is never retried.
    CONNECT_TRIES = 4

    def __init__(self, timeout=10):
        sys.path.insert(0, str(PYREMOTE))
        import remote_execution as r
        self.r = r
        last = None
        for attempt in range(self.CONNECT_TRIES):
            self.re = r.RemoteExecution(r.RemoteExecutionConfig())
            self.re.start()
            t0 = time.time()
            while not self.re.remote_nodes and time.time() - t0 < timeout:
                time.sleep(0.25)
            nodes = self.re.remote_nodes
            if not nodes:
                self.re.stop()
                raise ConnectionError("no editor answered Python Remote Execution (is the editor open, and Project Settings > Python > Enable Remote Execution on?)")
            want = str(PROJECT.parent).lower().replace("\\", "/")
            node = next((n for n in nodes if want in json.dumps(n).lower().replace("\\\\", "/")), nodes[0])
            try:
                self.re.open_command_connection(node["node_id"])
                return
            except RuntimeError as e:  # the editor did not open the command socket in time
                last = e
                self.re.stop()
                time.sleep(2 + 3 * attempt)
        raise ConnectionError(f"the editor answered but would not open a command connection after {self.CONNECT_TRIES} tries "
                              f"(busy: a long PCG generate, import or modal dialog?): {last}")

    def run(self, code):
        return self.re.run_command(code, unattended=False, exec_mode=self.r.MODE_EXEC_FILE)

    def close(self):
        try:
            self.re.close_command_connection()
        finally:
            self.re.stop()


# ---------------------------------------------------------------- wrapper
WRAPPER = r'''
import sys, os, json, traceback, time
CFG_PATH = r"%CFG%"
CFG = json.load(open(CFG_PATH, encoding="utf-8"))
os.environ.update(CFG["env"]); os.environ["UE_CLI_CFG"] = CFG_PATH
if CFG["helpers"] not in sys.path: sys.path.insert(0, CFG["helpers"])
class _Tee:
    def __init__(self, base): self.base = base; self.lines = []; self.buf = ""
    def write(self, t):
        self.buf += t
        while "\n" in self.buf:
            l, self.buf = self.buf.split("\n", 1); self.lines.append(l)
        try: self.base.write(t)
        except Exception: pass
    def flush(self):
        try: self.base.flush()
        except Exception: pass
_old = sys.stdout; _tee = _Tee(_old); sys.stdout = _tee
res = {"ok": False, "error": None, "final": False}; _t0 = time.time()
try:
    exec(compile(open(CFG["script"], encoding="utf-8").read(), CFG["script"], "exec"), {"__name__": "__main__", "__file__": CFG["script"]})
    res["ok"] = True
except SystemExit as e:
    res["ok"] = not e.code
except BaseException:
    _tb = traceback.format_exc().splitlines()
    res["error"] = chr(10).join(l for i, l in enumerate(_tb) if not ("wrapper.py" in l or (i > 0 and "wrapper.py" in _tb[i - 1])))
finally:
    sys.stdout = _old
    res["output"] = _tee.lines + ([_tee.buf] if _tee.buf else [])
    res["secs"] = round(time.time() - _t0, 2)
    try:
        prev = json.load(open(CFG["result"], encoding="utf-8")) if os.path.exists(CFG["result"]) else {}
    except Exception: prev = {}
    if not prev.get("final"): json.dump(res, open(CFG["result"], "w", encoding="utf-8"))
    if res["error"] and CFG["mode"] != "live":
        import unreal; unreal.SystemLibrary.quit_editor()
'''


def prepare(script_text, name, mode, env):
    run = RUNS / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    run.mkdir(parents=True, exist_ok=True)
    script = run / (name if name.endswith(".py") else name + ".py")
    script.write_text(script_text, encoding="utf-8")
    cfg = {"script": str(script), "result": str(run / "result.json"), "mode": mode, "env": env, "helpers": str(HERE)}
    (run / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    wrapper = run / "wrapper.py"
    wrapper.write_text(WRAPPER.replace("%CFG%", str(run / "cfg.json")), encoding="utf-8")
    return run, wrapper


def read_result(run):
    p = run / "result.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------- log helpers
NOISE = re.compile(r"LogPython: Display: (Running start-up|registering)|LogEOS|LogDerivedDataCache|LogSourceControl|LogWindows: Failed to load")
INTEREST = re.compile(r"LogPython: (Error|Warning)|Error:|Fatal|Ensure condition failed|Assertion failed|Failed to compile|Shader compile error|Unhandled Exception|Access violation|LogPCG: Error", re.I)


def clean(line):
    return re.sub(r"^\[\d{4}\.\d\d\.\d\d-\d\d\.\d\d\.\d\d:\d+\]\[\s*\d+\]", "", line).strip()


def log_errors(path, limit=15, since=0):
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[since:]
    seen, out = set(), []
    for l in lines:
        if INTEREST.search(l) and not NOISE.search(l):
            c = clean(l)[:300]
            if c not in seen:
                seen.add(c)
                out.append(c)
    return out[-limit:]


# ---------------------------------------------------------------- run
def run_script(script_text, name, mode, timeout, env, force=False, as_json=False, max_lines=60):
    eds = editors()
    user = [e for e in eds if e["kind"] == "user"]
    if mode == "auto":
        mode = "live" if user else "headless"
    if mode != "live" and user and not force:
        return finish_report({"ok": False, "code": REFUSED, "mode": mode, "error":
                              f"refused: the editor is open (pid {user[0]['pid']}). Close it WITHOUT saving, or use --mode live, or --force for a read-only probe."}, as_json, max_lines)
    stale = [e for e in eds if e["kind"] in ("stale", "ours")]
    if mode != "live" and stale:
        for e in stale:
            kill(e["pid"])
    env = {**({"UE_MAP": DEFAULT_MAP} if DEFAULT_MAP else {}), **env}
    run, wrapper = prepare(script_text, name, mode, env)
    t0 = time.time()
    rep = {"mode": mode, "run": str(run)}
    try:
        if mode == "live":
            live = Live()
            try:
                r = live.run(f'exec(compile(open(r"{wrapper}", encoding="utf-8").read(), r"{wrapper}", "exec"))')
            finally:
                live.close()
            res = read_result(run) or {"ok": bool(r.get("success")), "error": str(r.get("result")), "output": [o.get("output", "").rstrip() for o in r.get("output", [])]}
            rep.update(res)
        else:
            logf = run / "ue.log"
            if mode == "headless" or mode == "gpu":
                cmd = [str(EXE_CMD), str(PROJECT), "-run=pythonscript", f"-script={wrapper}", "-unattended", "-nop4", "-nosplash", "-stdout", "-FullStdOutLogOutput"]
                cmd += ["-NullRHI"] if mode == "headless" else ["-AllowCommandletRendering", "-RenderOffscreen"]
            else:
                cmd = [str(EXE), str(PROJECT), f'-ExecCmds=py {str(wrapper).replace(chr(92), "/")}', "-RenderOffscreen", "-unattended", "-nosplash", "-nop4", "-log", f"-abslog={logf}"]
            with open(run / "stdout.log", "w", encoding="utf-8", errors="replace") as so:
                p = subprocess.Popen(cmd, stdout=so, stderr=subprocess.STDOUT)
                try:
                    p.wait(timeout=timeout)
                    rep["exit"] = p.returncode
                except subprocess.TimeoutExpired:
                    kill(p.pid)
                    rep["timeout"] = True
            res = read_result(run)
            if res:
                rep.update(res)
            else:
                rep.update({"ok": False, "error": "no result: the script never ran (engine crashed, project failed to load, or bad path)"})
            rep["errors"] = log_errors(logf if logf.exists() else run / "stdout.log", 12)
            if rep.get("timeout"):
                rep["ok"] = False
                rep["error"] = (rep.get("error") or "") + f" timed out after {timeout}s and was killed" + ("" if rep.get("final") else " (script never called ueh.finish()/quit)")
    except ConnectionError as e:
        rep.update({"ok": False, "code": NO_EDITOR, "error": str(e)})
    rep["secs_total"] = round(time.time() - t0, 1)
    rep.setdefault("code", OK if rep.get("ok") else (TIMEOUT if rep.get("timeout") else SCRIPT_ERROR))
    return finish_report(rep, as_json, max_lines)


def finish_report(rep, as_json, max_lines):
    if as_json:
        print(json.dumps(rep, indent=1, default=str))
        return rep.get("code", 1)
    head = ("ok" if rep.get("ok") else "FAILED") + f" · {rep.get('mode')} · {rep.get('secs_total', rep.get('secs', '?'))}s"
    if rep.get("msg"):
        head += f" · {rep['msg']}"
    print(head)
    out = [l for l in rep.get("output", []) if l.strip()]
    if len(out) > max_lines:
        h = max_lines // 2
        out = out[:h] + [f"... {len(out) - max_lines} lines hidden ..."] + out[-(max_lines - h):]
    for l in out:
        print(l)
    err = rep.get("error") or rep.get("final_error")
    if err:
        print("ERROR:", err.strip())
    for l in (rep.get("errors", []) if not rep.get("ok") else []):
        print("log:", l)
    if rep.get("run") and not rep.get("ok"):
        print("run dir:", rep["run"])
    return rep.get("code", 1)


# ---------------------------------------------------------------- commands
def cmd_status(a):
    eds = editors()
    info = {"project": str(PROJECT), "editors": [{k: e[k] for k in ("pid", "kind")} for e in eds]}
    try:
        live = Live(timeout=4)
        r = live.run('import unreal\nw = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()\nprint("MAP", w.get_path_name() if w else None)')
        live.close()
        m = next((o["output"].strip() for o in r.get("output", []) if "MAP" in o.get("output", "")), "?")
        info["live"] = True
        info["map"] = m.replace("MAP ", "")
    except ConnectionError:
        info["live"] = False
    print(json.dumps(info, indent=1) if a.json else
          f"project: {PROJECT.name}\neditors: " + (", ".join(f"{e['kind']}#{e['pid']}" for e in eds) or "none") + f"\nlive: {info['live']}" + (f"\nmap: {info.get('map')}" if info["live"] else ""))
    return OK


def cmd_run(a):
    path = pathlib.Path(a.script).resolve()
    if not path.exists():
        print(f"no such script: {path}")
        return REFUSED
    env = dict(kv.split("=", 1) for kv in (a.env or []))
    env["UE_CLI_ARGS"] = json.dumps(a.args or [])
    return run_script(path.read_text(encoding="utf-8"), path.name, a.mode, a.timeout, env, a.force, a.json, a.lines)


def cmd_eval(a):
    code = a.code if "\n" in a.code or ";" in a.code or "=" in a.code or a.code.startswith(("import ", "for ", "print")) else f"print({a.code})"
    return run_script("import unreal, ueh\n" + code + "\n", "eval.py", a.mode, a.timeout, {}, a.force, a.json, a.lines)


ACTORS_SCRIPT = '''
import unreal, ueh, os, json
a = json.loads(os.environ["UE_CLI_ARGS"])
ueh.load_level(a[2]) if a[2] else None
n = 0
for x in ueh.actors(a[0] or None, a[1] or None):
    l = x.get_actor_location()
    print(f"{x.get_class().get_name()} | {x.get_actor_label()} | {l.x:.0f},{l.y:.0f},{l.z:.0f}")
    n += 1
    if n >= a[3]: print("... limit reached"); break
print(f"{n} actors")
'''


def cmd_actors(a):
    env = {"UE_CLI_ARGS": json.dumps([a.cls or "", a.label or "", a.map or "", a.limit])}
    return run_script(ACTORS_SCRIPT, "actors.py", a.mode, a.timeout, env, a.force, a.json, 400)


def cmd_save(a):
    return run_script("import unreal, ueh\nprint('saved', ueh.save_dirty())\n", "save.py", "live", 60, {}, True, a.json, 20)


def cmd_log(a):
    if a.errors:
        for l in log_errors(LOG, a.n):
            print(l)
        return OK
    if not LOG.exists():
        print("no log:", LOG)
        return REFUSED
    lines = [clean(l) for l in LOG.read_text(encoding="utf-8", errors="replace").splitlines() if not NOISE.search(l)]
    if a.grep:
        rx = re.compile(a.grep, re.I)
        lines = [l for l in lines if rx.search(l)]
    last, out, rep = None, [], 0
    for l in lines[-a.n * 4:]:
        if l == last:
            rep += 1
            continue
        if rep:
            out.append(f"   (x{rep + 1})")
        out.append(l[:240]); last, rep = l, 0
    print("\n".join(out[-a.n:]))
    return OK


def cmd_open(a):
    if any(e["kind"] == "user" for e in editors()):
        print("editor already open")
        return OK
    subprocess.Popen([str(EXE), str(PROJECT), *filter(None, [_fix_map(a.map) or DEFAULT_MAP])], cwd="C:\\", creationflags=0x00000008 | 0x00000200, close_fds=True)
    print("editor starting")
    if a.wait:
        t0 = time.time()
        while time.time() - t0 < a.timeout:
            try:
                Live(timeout=3).close()
                print(f"ready after {int(time.time() - t0)}s")
                return OK
            except ConnectionError:
                time.sleep(3)
        print("started but live connection not available yet (Remote Execution on?)")
        return TIMEOUT
    return OK


def _user_editors():
    return [e for e in editors() if e["kind"] == "user"]


PIE_SCRIPT = '''
import unreal, ueh, os
op = os.environ["UE_CLI_OP"]
les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
gw = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
if op == "start":
    if gw: print("PIE already running:", gw.get_name())
    else: les.editor_request_begin_play(); print("PIE start requested")
elif op == "stop":
    if not gw: print("PIE not running")
    else: les.editor_request_end_play(); print("PIE stop requested")
else:
    if not gw: print("PIE: off")
    else:
        pawn = unreal.GameplayStatics.get_player_pawn(gw, 0)
        print("PIE: on", gw.get_name(), "| pawn", pawn.get_name() if pawn else None, "| time %.1fs" % unreal.GameplayStatics.get_time_seconds(gw))
'''


def cmd_pie(a):
    """Play In Editor: start / stop / status (start and stop wait until the game world is up / gone)."""
    rc = run_script(PIE_SCRIPT, "pie.py", "live", 60, {"UE_CLI_OP": a.op}, True, a.json, 20)
    if rc != OK or a.op == "status" or not a.wait:
        return rc
    want = a.op == "start"
    t0 = time.time()
    while time.time() - t0 < a.timeout:
        time.sleep(1)
        try:
            live = Live(timeout=4)
            r = live.run('import unreal\nprint("GW", unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world() is not None)')
            live.close()
            up = any("GW True" in o.get("output", "") for o in r.get("output", []))
            if up == want:
                print(f"PIE {'running' if want else 'stopped'} after {int(time.time() - t0) + 1}s")
                return OK
        except ConnectionError:
            pass
    print("PIE state did not change in time")
    return TIMEOUT


CON_SCRIPT = '''
import unreal, os, json
w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
where = "game" if w else "editor"
w = w or unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
for c in json.loads(os.environ["UE_CLI_CMDS"]):
    unreal.SystemLibrary.execute_console_command(w, c)
    print(f"[{where}] {c}")
'''


def cmd_con(a):
    """Console commands (';'-separated) in the PIE world if one runs, else the editor world."""
    cmds = [c.strip() for c in ";".join(a.cmd).split(";") if c.strip()]
    return run_script(CON_SCRIPT, "con.py", "live", 60, {"UE_CLI_CMDS": json.dumps(cmds)}, True, a.json, 40)


def cmd_live(a):
    """Live Coding: patch the running editor (and PIE) with the changed C++ without closing anything. Waits for the result
    in the editor log. Changes to class layouts, new UPROPERTYs or static defaults still need `ue build --restart`."""
    start = LOG.stat().st_size if LOG.exists() else 0
    rc = run_script(CON_SCRIPT, "con.py", "live", 60, {"UE_CLI_CMDS": json.dumps(["LiveCoding.Compile"])}, True, False, 40)
    if rc:
        return rc
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        time.sleep(2)
        try:
            with open(LOG, "rb") as f:
                f.seek(start)
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        for line in text.splitlines():
            if "LogLiveCoding" in line and ("error" in line.lower() or " : error" in line):
                print(line.split("Display: ", 1)[-1])
        if "Live coding succeeded" in text:
            print("live coding succeeded")
            return 0
        if "No changes detected" in text or "Live coding failed" in text or "has failed" in text:
            msg = "no changes" if "No changes detected" in text else "live coding FAILED (see ue log)"
            print(msg)
            return 0 if msg == "no changes" else 1
    print(f"live coding: no result after {a.timeout}s (still compiling? see ue log)")
    return 1


CAM_SCRIPT = '''
import unreal, os, json
ues = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
p = json.loads(os.environ["UE_CLI_CAM"])
if p:
    loc, rot = ues.get_level_viewport_camera_info()
    x = p.get("x", loc.x); y = p.get("y", loc.y); z = p.get("z", loc.z)
    if p.get("ground") is not None:
        hit = unreal.SystemLibrary.line_trace_single(ues.get_editor_world(), unreal.Vector(x, y, 1e6), unreal.Vector(x, y, -1e6),
              getattr(unreal.TraceTypeQuery, "ECC_VISIBILITY", None) or unreal.TraceTypeQuery.TRACE_TYPE_QUERY1, False, [], unreal.DrawDebugTrace.NONE, True)
        if hit:
            z = hit.to_tuple()[4].z + p["ground"]
    r = unreal.Rotator(pitch=p.get("pitch", rot.pitch), yaw=p.get("yaw", rot.yaw), roll=0.0)
    ues.set_level_viewport_camera_info(unreal.Vector(x, y, z), r)
loc, rot = ues.get_level_viewport_camera_info()
print(f"cam {loc.x:.0f} {loc.y:.0f} {loc.z:.0f}  pitch {rot.pitch:.1f} yaw {rot.yaw:.1f}")
print(f"(again: ue cam {loc.x:.0f} {loc.y:.0f} {loc.z:.0f} --pitch {rot.pitch:.1f} --yaw {rot.yaw:.1f})")
'''


def cmd_cam(a):
    """Editor viewport camera: print it, or move it (x y [z], --ground H = H cm above whatever is under x,y)."""
    p = {}
    for k, v in (("x", a.x), ("y", a.y), ("z", a.z), ("pitch", a.pitch), ("yaw", a.yaw), ("ground", a.ground)):
        if v is not None:
            p[k] = v
    if ("x" in p) != ("y" in p):
        print("give both x and y")
        return REFUSED
    return run_script(CAM_SCRIPT, "cam.py", "live", 60, {"UE_CLI_CAM": json.dumps(p)}, True, a.json, 10)


def _read_csv_profile(path):
    import csv
    rows = list(csv.reader(path.read_text(encoding="utf-8", errors="replace").splitlines()))
    head, data = rows[0], []
    for r in rows[1:]:
        if len(r) != len(head) or r == head:
            continue
        try:
            data.append([float(v) if v else 0.0 for v in r])
        except ValueError:
            continue
    return head, data


def cmd_perf(a):
    """Frame / thread / GPU-pass times and memory over N frames via the CSV profiler (editor viewport or PIE).
    ProfileGPU is not used: the editor log cuts its long table lines, so the pass names are lost."""
    folder = PROJECT.parent / "Saved/Profiling/CSV"
    t0 = time.time()
    rc = run_script(CON_SCRIPT, "con.py", "live", 60, {"UE_CLI_CMDS": json.dumps(
        ["r.GPUCsvStatsEnabled 1", f"csvprofile frames={a.frames}"])}, True, False, 5)
    if rc != OK:
        return rc
    path, size = None, -1
    while time.time() - t0 < a.timeout:
        new = [p for p in folder.glob("*.csv") if p.stat().st_mtime >= t0 - 1] if folder.exists() else []
        if new:
            cand = max(new, key=lambda p: p.stat().st_mtime)
            s = cand.stat().st_size
            if cand == path and s == size and s > 0:
                break
            path, size = cand, s
        time.sleep(1.0)
    else:
        print("no CSV profile written in time (is the viewport realtime / the editor ticking?)")
        return TIMEOUT
    head, data = _read_csv_profile(path)
    if not data:
        print("empty CSV profile:", path)
        return SCRIPT_ERROR
    avg = {h: sum(r[i] for r in data) / len(data) for i, h in enumerate(head)}
    peak = {h: max(r[i] for r in data) for i, h in enumerate(head)}
    out = {"csv": str(path), "frames": len(data), "avg": avg}
    if a.json:
        print(json.dumps(out, indent=1))
        return OK
    print(f"{len(data)} frames  ({path.name})")
    for k in ("FrameTime", "GameThreadTime", "RenderThreadTime", "RHIThreadTime", "GPUTime"):
        if k in avg:
            print(f"  {k:18s} avg {avg[k]:7.2f} ms   peak {peak[k]:7.2f}")
    gpu = sorted(((v, h) for h, v in avg.items() if h.startswith("GPU/") and v > 0.05), reverse=True)
    if gpu:
        print("  GPU passes (avg ms):")
        for v, h in gpu[:a.top]:
            print(f"    {v:7.2f}  {h[4:]}")
    mem = [(h, v) for h, v in avg.items() if re.search(r"Mem|MB$", h) and v > 0]
    for h, v in sorted(mem)[:16]:
        print(f"  {h:34s} {v:9.1f}")
    return OK


def cmd_shot(a):
    """High-res screenshot of the active viewport (the PIE view while playing) to a PNG; waits for the file."""
    out = pathlib.Path(a.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    if a.wait > 0:
        time.sleep(a.wait)
    if a.ui:
        try:
            pie = _editor_state().get("pie")
        except Exception:
            pie = True
        if not pie:
            # `Shot showui` only writes a file for a game viewport: in the editor it timed out with nothing written.
            print("note: --ui needs PIE (the editor viewport's overlays, e.g. stat unit, cannot be captured); "
                  "plain screenshot instead. For frame/GPU numbers use `ue perf`.")
            a.ui = False
    if a.ui:
        # HighResShot renders the scene only; Shot showui grabs the viewport with its Slate widgets
        # (HUD menus, viewport overlays) into Saved/Screenshots/WindowsEditor under its own name
        shots = PROJECT.parent / "Saved/Screenshots/WindowsEditor"
        t0 = time.time()
        rc = run_script(CON_SCRIPT, "con.py", "live", 60, {"UE_CLI_CMDS": json.dumps(["Shot showui"])}, True, False, 5)
        if rc != OK:
            return rc
        while time.time() - t0 < a.timeout:
            new = [p for p in shots.glob("*.png") if p.stat().st_mtime >= t0 - 1] if shots.exists() else []
            if new:
                time.sleep(0.5)
                src = max(new, key=lambda p: p.stat().st_mtime)
                src.replace(out)
                print(out)
                return OK
            time.sleep(0.5)
        print("screenshot not written in time (Shot showui)")
        return TIMEOUT
    rc = run_script(f"import unreal\nunreal.AutomationLibrary.take_high_res_screenshot({a.width}, {a.height}, {str(out)!r})\n",
                    "shot.py", "live", 120, {}, True, False, 5)
    if rc != OK:
        return rc
    t0 = time.time()
    while time.time() - t0 < a.timeout:
        if out.exists() and out.stat().st_size > 0:
            time.sleep(0.3)
            print(out)
            return OK
        time.sleep(0.5)
    print("screenshot not written in time:", out)
    return TIMEOUT


CLOSE_CHECK = '''
import unreal, json
dirty = [p.get_name() for p in unreal.EditorLoadingAndSavingUtils.get_dirty_content_packages() + unreal.EditorLoadingAndSavingUtils.get_dirty_map_packages()]
gw = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
ew = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
print("STATE", json.dumps({"dirty": dirty, "pie": gw is not None, "map": ew.get_path_name().split(".")[0] if ew else None}))
'''


def _editor_state():
    live = Live(timeout=6)
    try:
        r = live.run(CLOSE_CHECK)
    finally:
        live.close()
    for o in r.get("output", []):
        t = o.get("output", "")
        if t.startswith("STATE "):
            return json.loads(t[6:])
    raise ConnectionError("editor did not report its state")


def close_editor(stop_pie=False, save=False, discard=False, timeout=120):
    """Close the user's editor safely. Returns (code, map that was open)."""
    if not _user_editors():
        print("no editor open")
        return OK, None
    try:
        st = _editor_state()
    except ConnectionError as e:
        print("refused: can't check the editor's state:", e)
        return NO_EDITOR, None
    if st["pie"]:
        if not stop_pie:
            print("refused: PIE is running (someone may be playing). Use --stop-pie to end it first.")
            return REFUSED, st["map"]
        run_script(PIE_SCRIPT, "pie.py", "live", 60, {"UE_CLI_OP": "stop"}, True, False, 5)
        time.sleep(3)
    if st["dirty"]:
        if save:
            run_script("import unreal, ueh\nprint('saved', ueh.save_dirty())\n", "save.py", "live", 120, {}, True, False, 5)
        elif not discard:
            print("refused: unsaved packages:", ", ".join(st["dirty"][:12]), "\n  use --save to save them or --discard to drop them")
            return REFUSED, st["map"]
    try:
        live = Live(timeout=6)
        try:
            live.run("import unreal\nunreal.SystemLibrary.quit_editor()")
        finally:
            live.close()
    except Exception:
        pass
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not _user_editors():
            print(f"editor closed after {int(time.time() - t0)}s (map was {st['map']})")
            return OK, st["map"]
        time.sleep(2)
    print("editor still running after", timeout, "s (a modal dialog may be open)")
    return TIMEOUT, st["map"]


def cmd_close(a):
    return close_editor(a.stop_pie, a.save, a.discard, a.timeout)[0]


def _fix_map(m):
    """Git Bash turns /Game/... into C:/Program Files/Git/Game/...: undo it."""
    if m and "/Game/" in m.replace("\\", "/") and not m.startswith("/Game/"):
        return "/Game/" + m.replace("\\", "/").split("/Game/", 1)[1]
    return m


def _open(map_path, timeout=600):
    subprocess.Popen([str(EXE), str(PROJECT), *filter(None, [map_path or DEFAULT_MAP])], cwd="C:\\", creationflags=0x00000008 | 0x00000200, close_fds=True)
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            Live(timeout=3).close()
            print(f"editor ready after {int(time.time() - t0)}s on {map_path or DEFAULT_MAP or 'the default map'}")
            return OK
        except ConnectionError:
            time.sleep(3)
    print("editor started but the live connection isn't up yet")
    return TIMEOUT


def cmd_build(a):
    """Build the editor target with UBT. With --restart: close the editor safely, build, reopen it on the same map."""
    target = a.target or PROJECT.stem + "Editor"
    # Build.bat goes through cmd.exe, which would run what follows a & or | in an argument
    if not re.fullmatch(r"\w+", target) or not re.fullmatch(r"\w+", a.config) or re.search(r'[&|<>^%!"]', str(PROJECT)):
        print(f"refused: unsafe target, config or project path for Build.bat: {target} {a.config} {PROJECT}")
        return REFUSED
    reopen = None
    if _user_editors():
        if not a.restart:
            print("refused: the editor is open (UBT can't replace its DLLs). Use --restart, or `ue close` first.")
            return REFUSED
        code, reopen = close_editor(a.stop_pie, a.save, a.discard)
        if code != OK:
            return code
    bat = ENGINE / "Engine/Build/BatchFiles/Build.bat"
    t0 = time.time()
    p = subprocess.run([str(bat), target, "Win64", a.config, f"-Project={PROJECT}", "-WaitMutex"], capture_output=True, text=True, errors="replace")
    keep = re.compile(r"error|warning C\d|Result:|Total execution", re.I)
    lines = [l for l in (p.stdout + p.stderr).splitlines() if keep.search(l)]
    print("\n".join(lines[-40:]) or "(no output)")
    ok = p.returncode == 0
    print(("build ok" if ok else f"BUILD FAILED (exit {p.returncode})") + f" · {round(time.time() - t0, 1)}s")
    if reopen is not None or a.open is not None:
        rc = _open(reopen or _fix_map(a.open) or None)
        if ok and rc != OK:
            return rc
    return OK if ok else SCRIPT_ERROR


def cmd_test(a):
    """Automation tests in a separate headless editor process (the open editor, idling in the background at a
    few FPS, never reaches the 10 FPS the test runner waits for). Safe while the user's editor is open."""
    run = RUNS / (time.strftime("%Y%m%d-%H%M%S-") + "test-" + uuid.uuid4().hex[:4])
    run.mkdir(parents=True, exist_ok=True)
    logf = run / "test.log"
    cmd = [str(EXE_CMD), str(PROJECT), f'-ExecCmds=Automation RunTests {a.filter};Quit', '-TestExit=Automation Test Queue Empty',
           "-unattended", "-nullrhi", "-nosplash", "-nop4", "-nosound", "-log", f"-abslog={logf}"]
    t0 = time.time()
    with open(run / "stdout.log", "w", encoding="utf-8", errors="replace") as so:
        p = subprocess.Popen(cmd, stdout=so, stderr=subprocess.STDOUT)
        try:
            p.wait(timeout=a.timeout)
        except subprocess.TimeoutExpired:
            kill(p.pid)
            print(f"TIMEOUT after {a.timeout}s (killed); log: {logf}")
            return TIMEOUT
    text = logf.read_text(encoding="utf-8", errors="replace") if logf.exists() else ""
    results = re.findall(r"Test Completed\. Result=\{(\w+)\} Name=\{([^}]*)\} Path=\{([^}]*)\}", text)
    for res, name, path in results:
        print(f"{'ok  ' if res == 'Success' else 'FAIL'} {path}")
    if a.verbose or any(r[0] != "Success" for r in results):
        for l in text.splitlines():
            if re.search(r"LogAutomationController: (Error|Warning)|Automation.*Error:", l):
                print("  ", clean(l)[:300])
    passed = sum(1 for r in results if r[0] == "Success")
    print(f"{passed}/{len(results)} passed · {round(time.time() - t0, 1)}s" + ("" if results else f" (no tests matched '{a.filter}'? log: {logf})"))
    return OK if results and passed == len(results) else SCRIPT_ERROR


NIAGARA_SCRIPT = """
import importlib, json, os, sys, unreal
import ue_niagara
importlib.reload(ue_niagara)          # the editor's Python lives on between runs: always take the file on disk
args = json.loads(os.environ["UE_CLI_NIAGARA"])
ue_niagara.main(args)
"""


def _niagara_issues(path, timeout):
    """Wait for the system's compile and print its stack issues (the toolset call is async: it completes on a later
    editor tick, so it is started in one remote call and polled from the next ones)."""
    t0 = time.time()
    rc = run_script(NIAGARA_SCRIPT, "niagara.py", "live", 120, {"UE_CLI_NIAGARA": json.dumps({"op": "issues_start", "path": path})}, True, False, 10)
    if rc != OK:
        return rc
    while time.time() - t0 < timeout:
        time.sleep(1.5)
        live = Live(timeout=4)
        try:
            r = live.run("import ue_niagara\nue_niagara.main({'op': 'issues_poll'})")
        finally:
            live.close()
        out = "".join(o.get("output", "") for o in r.get("output", []))
        if "PENDING" in out:
            continue
        print(out.rstrip())
        return SCRIPT_ERROR if "ISSUES_ERRORS" in out else OK
    print(f"stack issues: compile still running after {timeout}s (check the system in the Niagara editor)")
    return TIMEOUT


def cmd_niagara(a):
    """Niagara authoring on top of UE 5.8's NiagaraToolsets (NiagaraExternalEditUtilities) in the open editor."""
    if a.op == "inspect":
        out = RUNS / f"niagara-{uuid.uuid4().hex[:8]}.json"
        args = {"op": "inspect", "path": _fix_map(a.target), "json": a.json, "emitter": a.emitter, "all_inputs": a.all_inputs, "out": str(out) if a.json else None}
        if not a.json:
            return run_script(NIAGARA_SCRIPT, "niagara.py", "live", a.timeout, {"UE_CLI_NIAGARA": json.dumps(args)}, True, False, a.lines)
        RUNS.mkdir(parents=True, exist_ok=True)
        with open(os.devnull, "w") as dn:          # keep stdout pure JSON: the run report goes nowhere unless it failed
            old, sys.stdout = sys.stdout, dn
            try:
                rc = run_script(NIAGARA_SCRIPT, "niagara.py", "live", a.timeout, {"UE_CLI_NIAGARA": json.dumps(args)}, True, True, a.lines)
            finally:
                sys.stdout = old
        if rc != OK or not out.exists():
            return run_script(NIAGARA_SCRIPT, "niagara.py", "live", a.timeout, {"UE_CLI_NIAGARA": json.dumps(dict(args, json=False, out=None))}, True, False, 40) or rc
        print(out.read_text(encoding="utf-8"))
        out.unlink()
        return OK
    spec_path = pathlib.Path(a.target).resolve()
    if not spec_path.exists():
        print(f"no such spec: {spec_path}")
        return REFUSED
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"bad JSON in {spec_path}: {e}")
        return REFUSED
    args = {"op": "build", "spec": spec, "spec_path": str(spec_path), "dry_run": a.dry_run, "save": not a.no_save}
    rc = run_script(NIAGARA_SCRIPT, "niagara.py", "live", a.timeout, {"UE_CLI_NIAGARA": json.dumps(args)}, True, False, a.lines)
    if rc != OK or a.dry_run or a.no_issues:
        return rc
    return _niagara_issues(_fix_map(spec["system"]), 180)


def cmd_kill_stale(a):
    n = 0
    for e in editors():
        if e["kind"] in ("stale", "ours"):
            kill(e["pid"])
            print("killed", e["kind"], e["pid"])
            n += 1
    print(f"{n} killed; user editors untouched")
    return OK


def main():
    global PROJECT, LOG
    for st in (sys.stdout, sys.stderr):
        try: st.reconfigure(encoding="utf-8")
        except Exception: pass
    p = argparse.ArgumentParser(prog="ue", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, timeout=300):
        sp.add_argument("--mode", default="auto", choices=["auto", "live", "headless", "gpu", "ticking"])
        sp.add_argument("--timeout", type=int, default=timeout)
        sp.add_argument("--force", action="store_true", help="allow headless/ticking even though the editor is open (read-only probes only)")
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--lines", type=int, default=60)

    s = sub.add_parser("status"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_status)
    s = sub.add_parser("run"); s.add_argument("script"); s.add_argument("--env", action="append", help="KEY=VALUE, repeatable"); s.add_argument("args", nargs="*"); common(s); s.set_defaults(f=cmd_run)
    s = sub.add_parser("eval"); s.add_argument("code"); common(s, 120); s.set_defaults(f=cmd_eval)
    s = sub.add_parser("actors"); s.add_argument("--cls"); s.add_argument("--label"); s.add_argument("--map"); s.add_argument("--limit", type=int, default=200); common(s, 180); s.set_defaults(f=cmd_actors)
    s = sub.add_parser("save"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_save)
    s = sub.add_parser("log"); s.add_argument("--errors", action="store_true"); s.add_argument("-n", type=int, default=40); s.add_argument("--grep"); s.set_defaults(f=cmd_log)
    s = sub.add_parser("open"); s.add_argument("map", nargs="?"); s.add_argument("--wait", action="store_true"); s.add_argument("--timeout", type=int, default=600); s.set_defaults(f=cmd_open)
    s = sub.add_parser("kill-stale"); s.set_defaults(f=cmd_kill_stale)
    s = sub.add_parser("pie", help="Play In Editor: start | stop | status")
    s.add_argument("op", choices=["start", "stop", "status"]); s.add_argument("--no-wait", dest="wait", action="store_false")
    s.add_argument("--timeout", type=int, default=60); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_pie)
    s = sub.add_parser("con", help="console commands (';'-separated) in the PIE world, else the editor world")
    s.add_argument("cmd", nargs="+"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_con)
    s = sub.add_parser("live", help="Live Coding compile into the running editor / PIE (no restart); waits for the result")
    s.add_argument("--timeout", type=int, default=600); s.set_defaults(f=cmd_live)
    s = sub.add_parser("shot", help="screenshot of the active viewport (PIE view while playing)")
    s.add_argument("out"); s.add_argument("--width", type=int, default=1280); s.add_argument("--height", type=int, default=720)
    s.add_argument("--wait", type=float, default=0, help="seconds to wait before capturing"); s.add_argument("--timeout", type=int, default=90)
    s.add_argument("--ui", action="store_true", help="include Slate viewport widgets (menus, overlays) via Shot showui; PIE only"); s.set_defaults(f=cmd_shot)
    s = sub.add_parser("cam", help="editor viewport camera: print it, or move it (x y [z] / --ground H)")
    s.add_argument("x", type=float, nargs="?"); s.add_argument("y", type=float, nargs="?"); s.add_argument("z", type=float, nargs="?")
    s.add_argument("--pitch", type=float); s.add_argument("--yaw", type=float)
    s.add_argument("--ground", type=float, help="put the camera this many cm above whatever is under x,y (ignores z)")
    s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_cam)
    s = sub.add_parser("perf", help="frame/thread/GPU-pass times and memory over N frames (CSV profiler)")
    s.add_argument("--frames", type=int, default=120); s.add_argument("--top", type=int, default=15)
    s.add_argument("--timeout", type=int, default=90); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_perf)
    s = sub.add_parser("test", help="automation tests in a separate headless process (fine while the editor is open)")
    s.add_argument("filter"); s.add_argument("--timeout", type=int, default=900); s.add_argument("-v", "--verbose", action="store_true"); s.set_defaults(f=cmd_test)

    def guards(sp):
        sp.add_argument("--stop-pie", action="store_true", help="end a running PIE session first (else refused)")
        sp.add_argument("--save", action="store_true", help="save unsaved packages first (else refused)")
        sp.add_argument("--discard", action="store_true", help="close without saving unsaved packages")
    s = sub.add_parser("close", help="close the editor safely (refuses while PIE runs or packages are unsaved)")
    guards(s); s.add_argument("--timeout", type=int, default=120); s.set_defaults(f=cmd_close)
    s = sub.add_parser("build", help="UBT build of the editor target (editor must be closed, or --restart)")
    guards(s); s.add_argument("--restart", action="store_true", help="close the editor safely, build, reopen it on the same map")
    s.add_argument("--open", nargs="?", const="", default=None, metavar="MAP", help="open the editor after building (optionally on MAP)")
    s.add_argument("--target"); s.add_argument("--config", default="Development"); s.set_defaults(f=cmd_build)
    s = sub.add_parser("niagara", help="Niagara systems: inspect an asset, or build/update one from a JSON spec (live editor)")
    s.add_argument("op", choices=["inspect", "build"]); s.add_argument("target", help="inspect: /Game/... system path; build: spec .json file")
    s.add_argument("--json", action="store_true", help="inspect: machine-readable output")
    s.add_argument("--emitter", help="inspect: only this emitter"); s.add_argument("--all-inputs", action="store_true", help="inspect: also hidden / static-switch-gated inputs")
    s.add_argument("--dry-run", action="store_true", help="build: validate the spec against the templates in a throwaway transient copy, change nothing")
    s.add_argument("--no-save", action="store_true", help="build: leave the system unsaved"); s.add_argument("--no-issues", action="store_true", help="build: skip waiting for the compile / stack issues")
    s.add_argument("--timeout", type=int, default=300); s.add_argument("--lines", type=int, default=400); s.set_defaults(f=cmd_niagara)
    import uefab; uefab.register(sub, sys.modules[__name__])  # `ue fab ...` lives in uefab.py
    import uepve; uepve.register(sub, sys.modules[__name__])  # `ue pve ...` lives in uepve.py
    if (HERE / "uegrip.py").exists():  # project-specific extra, git-ignored
        import uegrip; uegrip.register(sub, sys.modules[__name__])
    p.add_argument("--project", help="path to a .uproject (default: nearest one above the current directory, then ~/.ue-cli/config.json)")
    a = p.parse_args()
    if getattr(a, "project", None):
        PROJECT = pathlib.Path(a.project).resolve(); LOG = PROJECT.parent / "Saved/Logs" / (PROJECT.stem + ".log")
    if not PROJECT.is_file():
        p.error(f"no .uproject found ({PROJECT}): cd into a project, pass --project before the command, or set UE_PROJECT / \"project\" in ~/.ue-cli/config.json")
    sys.exit(a.f(a))


if __name__ == "__main__":
    main()

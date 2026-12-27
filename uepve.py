"""ue pve - Procedural Vegetation (PVE) assets from the command line.

The PVE editor's exporter is private, and PVE trees exported with Nanite voxel foliage keep only a proxy as their
editable source (the real geometry lives in the Nanite build). The UECliPVE helper plugin (plugin/UECliPVE,
`ue pve setup`) re-runs the asset's graph through PCG's public execution + inspection API and builds a plain,
non-Nanite static mesh from what feeds one of its Export nodes.

  ue pve setup                                   copy the helper plugin into <Project>/Plugins (then ue build --restart)
  ue pve exports <PVE asset>                     generate the graph, list its Export nodes (mesh name, triangles, materials)
  ue pve export <PVE asset> <export> <out path>  ... and write that export as a static mesh at <out path> (/Game/...)
"""
import ast
import json
import shutil
import time

U = None


class PveError(Exception):
    pass


def _eval(expr, timeout=60):
    live = U.Live(timeout=timeout)
    try:
        r = live.re.run_command(expr, unattended=True, exec_mode=live.r.MODE_EVAL_STATEMENT)
    finally:
        live.close()
    if not r.get("success"):
        raise PveError("editor: " + str(r.get("result"))[-600:])
    res = r.get("result")
    try:
        return ast.literal_eval(res)
    except Exception:
        return res


L = "__import__('unreal').UECliPVELibrary"


def _check():
    if not _eval("hasattr(__import__('unreal'), 'UECliPVELibrary')"):
        raise PveError("UECliPVE helper plugin not loaded: ue pve setup && ue build --restart")
    if _eval("__import__('unreal').get_editor_subsystem(__import__('unreal').UnrealEditorSubsystem).get_game_world() is not None"):
        raise PveError("Play In Editor is running: stop it first (the graph runs in the editor)")


def _generate(asset, timeout):
    err = _eval(f"{L}.start_generate({asset!r})")
    if err:
        raise PveError(err)
    t0 = time.time()
    while _eval(f"{L}.is_generating()"):
        if time.time() - t0 > timeout:
            raise PveError(f"graph still generating after {timeout}s")
        time.sleep(1.0)
    return time.time() - t0


def _paths(a):
    # Git Bash turns /Game/... into C:/Program Files/Git/Game/...: undo it.
    for k in ("asset", "out"):
        if getattr(a, k, None):
            setattr(a, k, U._fix_map(getattr(a, k)))


def cmd_exports(a):
    _paths(a)
    _check()
    took = _generate(a.asset, a.timeout)
    rows = json.loads(_eval(f"{L}.list_exports()"))
    if a.json:
        print(json.dumps(rows, indent=2))
        return U.OK
    print(f"generated in {took:.1f}s; {len(rows)} Export node(s)")
    for r in rows:
        mats = ", ".join(m.rsplit("/", 1)[-1] for m in r["materials"])
        print(f"  {r['mesh'] or '?':32} node '{r['node']}'  {'data' if r['has_data'] else 'NO DATA'} {r['data_class']}  "
              f"{r['vertices']} verts, {r['triangles']} tris  [{mats}]")
    return U.OK


def cmd_export(a):
    _paths(a)
    _check()
    took = _generate(a.asset, a.timeout)
    res = _eval(f"{L}.export_static_mesh({a.export!r}, {a.out!r})", timeout=600)
    if isinstance(res, str) and res.startswith("ERROR"):
        raise PveError(res)
    r = json.loads(res)
    if a.json:
        print(json.dumps(r, indent=2))
        return U.OK
    print(f"generated in {took:.1f}s -> {r['path']} ({'saved' if r['saved'] else 'NOT SAVED'})")
    print(f"  {r['vertices']} verts, {r['triangles']} tris, bounds {r['bounds_min']} .. {r['bounds_max']}")
    if r.get('bones'):
        print(f"  bones: {r['bones']}")
    for s in r["sections"]:
        print(f"  slot {s['slot']}: {s['triangles']} tris  {s['material'].rsplit('/', 1)[-1]}")
    return U.OK


def cmd_setup(a):
    src = U.HERE / "plugin" / "UECliPVE"
    dst = U.PROJECT.parent / "Plugins" / "UECliPVE"
    if dst.exists() and not a.update:
        print(f"already installed: {dst} (--update to refresh its source)")
        return U.OK
    for f in src.rglob("*"):
        if f.is_file() and not any(p in ("Binaries", "Intermediate") for p in f.relative_to(src).parts):
            t = dst / f.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
    print(f"installed {dst}\nnext: ue build --restart")
    return U.OK


def run(a):
    try:
        return a.pve_f(a)
    except PveError as e:
        print("FAILED:", e)
        return U.SCRIPT_ERROR
    except ConnectionError as e:
        print("FAILED:", e)
        return U.NO_EDITOR


def register(sub, ue_module):
    global U
    U = ue_module
    p = sub.add_parser("pve", help="Procedural Vegetation: exports | export | setup")
    ps = p.add_subparsers(dest="pve_cmd", required=True)
    s = ps.add_parser("exports", help="generate a PVE asset's graph and list its Export nodes")
    s.add_argument("asset"); s.add_argument("--timeout", type=int, default=300); s.add_argument("--json", action="store_true")
    s.set_defaults(pve_f=cmd_exports)
    s = ps.add_parser("export", help="generate and write one Export node's mesh as a plain static mesh")
    s.add_argument("asset"); s.add_argument("export", help="the Export node's mesh name (or node title)")
    s.add_argument("out", help="package path of the static mesh, e.g. /Game/TrunkSource/Beech_01_B_Source")
    s.add_argument("--timeout", type=int, default=300); s.add_argument("--json", action="store_true")
    s.set_defaults(pve_f=cmd_export)
    s = ps.add_parser("setup", help="copy the UECliPVE helper plugin into <Project>/Plugins (then ue build --restart)")
    s.add_argument("--update", action="store_true"); s.set_defaults(pve_f=cmd_setup)
    p.set_defaults(f=run)

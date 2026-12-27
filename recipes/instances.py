"""Per-mesh instance count and collision of every instanced-mesh actor (e.g. PCG output). Usage: ue run recipes/instances.py [--env NAME=regex]"""
import os, re, unreal, ueh
if os.environ.get("UE_MAP"): ueh.load_level(os.environ["UE_MAP"])
rx = re.compile(os.environ.get("NAME", "."))
rows = {}
for a in ueh.actors():
    for c in a.get_components_by_class(unreal.InstancedStaticMeshComponent):
        m = c.get_editor_property("static_mesh")
        if not m or not rx.search(m.get_name()): continue
        r = rows.setdefault(m.get_name(), [0, str(c.get_collision_profile_name()), str(m.get_editor_property("body_setup").get_editor_property("collision_trace_flag")).split(".")[-1].split(":")[0]])
        r[0] += c.get_instance_count()
for k, (n, prof, flag) in sorted(rows.items()): print(f"{k:42s} {n:6d}  {prof:12s} {flag}")
print(len(rows), "meshes,", sum(r[0] for r in rows.values()), "instances")

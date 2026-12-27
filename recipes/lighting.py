"""Print (or set) the main lighting values. Set with env: SUN=1.9 SKY=1.25 FOG=0.07  e.g. ue run recipes/lighting.py --env SUN=2.2"""
import os, unreal, ueh
def comp(label, cls):
    for a in ueh.actors(label=f"^{label}$"): return a.get_component_by_class(cls)
sun, sky, fog = comp("DirectionalLight", unreal.DirectionalLightComponent), comp("SkyLight", unreal.SkyLightComponent), comp("ExponentialHeightFog", unreal.ExponentialHeightFogComponent)
for env, c, prop in (("SUN", sun, "intensity"), ("SKY", sky, "intensity"), ("FOG", fog, "fog_density")):
    if env in os.environ: c.set_editor_property(prop, float(os.environ[env]))
print("sun", sun.get_editor_property("intensity"), "sky", sky.get_editor_property("intensity"), "fog", fog.get_editor_property("fog_density"))

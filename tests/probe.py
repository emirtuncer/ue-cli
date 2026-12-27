import os, unreal, ueh
if os.environ.get("UE_MAP"): ueh.load_level(os.environ["UE_MAP"])
w = ueh.world()
print("world", w.get_name(), "actors", len(ueh.actors()))

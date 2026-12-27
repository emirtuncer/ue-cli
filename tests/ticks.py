import unreal, ueh
def step(n):
    if n == 5: print("tick 5 reached")
    if n == 8: raise RuntimeError("deliberate tick error")
ueh.on_tick(step)

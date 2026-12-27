---
name: unreal
description: Drive Unreal Engine from the CLI with the `ue` command - run Python in the open editor or headless, start/stop PIE, console commands, screenshots, safely close/reopen the editor, C++ builds, inspect/build Niagara systems from JSON specs, list actors, tweak lighting, audit instances/collision, regenerate PCG, read filtered logs. Use for any Unreal Editor automation instead of hand-rolled run.sh/commandlet scripts.
---

# ue - Unreal from the command line

Always use `ue`, never raw `UnrealEditor-Cmd` / `rung.sh`. It captures tracebacks, trims output, kills hung runs, and refuses unsafe combinations.

## Pick the mode
| Situation | Command |
|---|---|
| Editor is open, quick look or tweak (lights, fog, post process, actors, materials) | `ue run X.py` (auto -> live) or `ue eval "..."` |
| Edit assets/maps on disk (mesh collision, PCG graph, material rebuild) | ask the user to **close the editor WITHOUT saving**, then `ue run X.py --mode headless` |
| Needs rendering or frame ticks (PCG generate, landscape import, render targets) | editor closed, `--mode ticking` and end the script with `ueh.finish()` or use `ueh.on_tick(fn)` |
| Not sure | `ue status` |

Why close the editor: a commandlet writes the same package files the open editor holds; if the user later saves, their copy overwrites yours. Live mode edits the open map in memory; tell the user to Ctrl+S or run `ue save`.

## Commands
`ue status` · `ue run SCRIPT [--env K=V] [--mode M] [--timeout S] [--json]` · `ue eval "unreal...."` · `ue actors --cls RE --label RE` · `ue save` · `ue log [--errors] [--grep RE] [-n N]` · `ue open [MAP] --wait` · `ue kill-stale`

Exit codes: 0 ok, 1 script error (traceback printed), 2 no editor / no live connection, 3 timeout (process killed), 4 refused.

## Play, build, open/close (the user wants these done through `ue`, never raw Build.bat / quit_editor)
| Need | Command |
|---|---|
| Start / stop / check Play In Editor | `ue pie start` · `ue pie stop` · `ue pie status` (start/stop wait for the game world) |
| Console commands / cvars in the running game | `ue con "stat fps; r.ScreenPercentage 80"` (editor world when no PIE) |
| Screenshot of the game view | `ue shot path.png [--wait 2]` (scene only); `--ui` keeps Slate widgets (menus, PDA, inventory) but grabs the whole editor window (PIE only; in the editor it falls back to a plain shot) |
| Put the editor camera somewhere / read where the user is looking | `ue cam` prints it; `ue cam X Y --ground 170 --pitch -10 --yaw 40` moves it (H cm above the ground under X,Y) |
| Frame / GPU-pass times, VRAM | `ue perf [--frames 120]` (CSV profiler; editor viewport or PIE). Not `ProfileGPU`: the log cuts its table lines and the pass names are lost; `stat unit` overlays do not show in `ue shot` |
| Automation tests | `ue test MyGame.Inventory` (separate headless process: works while the editor is open; the background editor is too slow for RunTests) |
| Close the editor | `ue close` (refuses while PIE runs or packages are unsaved; `--stop-pie`, `--save` / `--discard` to override) |
| C++ build (header / UPROPERTY changes) | `ue build --restart` (safe close, Build.bat, reopen on the same map); `ue build [--open [MAP]]` when already closed |
| C++ function-body change while the editor / PIE stays open | `ue live` (Live Coding compile, waits for `live coding succeeded` / `FAILED` / `no changes` in the log). Static defaults (CVars, constexpr), new members and UPROPERTYs still need `ue build --restart` |
| Open the editor | `ue open /Game/Maps/X --wait` (Git Bash path-mangling of /Game/... is undone) |

A running PIE may be the user playing: don't `--stop-pie` or send cvars into it unless you started it. Another Claude session may share the editor: tell it before `close` / `build --restart`.

## Fab marketplace (`ue fab`, live editor; code in uefab.py + plugin/UECliFab)
| Need | Command |
|---|---|
| Is it usable? | `ue fab status` (editor link, UECliFab helper loaded, Fab login + token expiry) |
| Log in | `ue fab login` (opens a Fab tab: the Fab plugin only does its silent saved-session login when a tab opens, so do this after each editor restart); `--portal` = browser login |
| Search | `ue fab search "fire" --free --type vfx --format unreal-engine -n 20 [--json]` (uid, type, price, formats, UE support, rating, title - seller) |
| Details | `ue fab info <uid or URL>` (licenses/prices, formats, UE versions, files, owned or not) |
| Owned items | `ue fab library [--grep RE] [--json]` |
| Add to project | `ue fab add <uid> [--format unreal-engine\|fbx\|gltf] [--file _mid] [--dry-run]` - asset packs -> `/Game/<Pack>`, fbx/gltf -> `/Game/Fab/<Name>`, Megascans -> `/Game/Fab/Megascans/...`; waits for "Fab workflow completed" in the log and prints the folder |
| First time in a project | `ue fab setup` copies the helper plugin into `<Project>/Plugins/UECliFab`, then `ue build --restart` |

Rules: never automate claiming / license acceptance - `add` on an unowned item prints the listing URL; the user claims it in a browser. `add` writes assets into the project: ask the user first; it refuses during PIE (`--during-pie`). The auth token is read with an eval-mode remote call and kept in memory only: never print, log or save it. Without the token every fab.com /i/ request gets a Cloudflare challenge.

## Niagara (`ue niagara`, live editor, UE 5.8 NiagaraToolsets)
| Need | Command |
|---|---|
| See a system: emitters, every stack module with input values (dynamic inputs expanded), renderers + materials + SubUV, user params | `ue niagara inspect /Game/.../NS_X [--emitter E] [--all-inputs]` |
| Same as JSON (raw input values usable as `{"struct": ...}` in a spec) | `ue niagara inspect /Game/.../NS_X --json` |
| Create / update a system from a spec, save, then wait for the compile and print stack issues | `ue niagara build spec.json` (`--dry-run` checks assets + prints the plan; `--no-save`; `--no-issues`) |

Inspect legend: `Input [Type S-] = value`; S = static switch (set it before the inputs it reveals), `-` = not editable now (gated); `-> X` = linked to parameter X; `hlsl:`; `Dyn(Min=..)` = dynamic input chain.

Spec (all keys optional except `system`; inputs apply in file order):
```json
{
  "system": "/Game/FX/NS_Example",
  "template_system": null,
  "rebuild": true,
  "system_properties": {"WarmupTime": 0.5},
  "user_parameters": [{"name": "Scale", "type": "float", "value": 1.0}, {"name": "Tint", "type": "color", "value": [1, 0.6, 0.3, 1]}],
  "emitters": [{
    "name": "Flame",
    "template": "/Niagara/DefaultAssets/Templates/Emitters/Fountain",
    "properties": {"bLocalSpace": true},
    "remove_modules": [["ParticleUpdate", "GravityForce"]],
    "add_modules": [{"script": "ParticleUpdate", "module": "/Niagara/Modules/Update/Forces/CurlNoiseForce", "after": "Drag"}],
    "disable_modules": [["ParticleSpawn", "ShapeLocation"]],
    "inputs": {
      "EmitterUpdate/SpawnRate": {"SpawnRate": 25},
      "ParticleSpawn/InitializeParticle": {
        "Lifetime Mode": "Random", "Lifetime Min": 0.6, "Lifetime Max": 0.9,
        "Color": {"link": "User.Tint", "type": "color"},
        "Sprite Size Mode": "Uniform", "Uniform Sprite Size": {"random": [10, 14]}
      },
      "ParticleUpdate/ScaleColor": {"Scale Alpha": {"hlsl": "1.0 - Particles.NormalizedAge"}}
    },
    "renderers": [{"class": "sprite", "material": "/Game/FX/M_Fire", "subimage": [8, 8], "properties": {"SortMode": "ViewDistance"}}]
  }]
}
```
- `template`: an emitter *asset* (`/Niagara/DefaultAssets/Templates/Emitters/Fountain|Minimal|SingleLoopingParticle|HangingParticulates|...`). Copying an emitter out of another system is refused: the copy keeps a private reference and the system won't save. To start from another system use `template_system` (a full copy; its emitters are then updated by name). No `template_system` = an empty system; the engine *system* templates are Lightweight (the toolset can't edit those).
- Reruns are idempotent: unchanged inputs print `=`, a dynamic input already of the wanted asset keeps its children.
- `rebuild: true` removes every emitter first (deterministic reruns); otherwise existing emitters (by name) are updated in place; `remove_other_emitters: true` drops emitters not in the spec.
- Script names: `EmitterSpawn`, `EmitterUpdate`, `ParticleSpawn`, `ParticleUpdate` (or the full `...Script`). Module names as `inspect` shows them (or the module asset's name); input names as shown, matched ignoring case/spaces.
- Values: number / bool / `[x,y(,z(,w))]` / `[r,g,b(,a)]` by the input's type; enums by display name (`"Random"`, `"Infinite"`) or `NewEnumeratorN`; `{"hlsl": "..."}` (a single rvalue, may read `Particles.NormalizedAge` etc.); `{"link": "User.Scale", "type": "float"}`; `{"random": [lo, hi]}` (RandomRange* dynamic input of the input's type); `{"dynamic": "RandomRangeFloat" | "/Niagara/DynamicInputs/...", "inputs": {"Minimum": 1, ...}}` (children set recursively); `{"di": {...data interface property JSON}}` (curves: copy the shape from `inspect --json`); `{"struct": ...}` raw.
- Renderers: index i in the list = renderer i (added if missing); `material`, `subimage` sugar, any other sprite property raw in `properties` (names as `inspect --json` prints them); `{"index": 1, "remove": true}`.
- `"strict": false` turns input errors into warnings. Stack issues (errors make exit code 1) print after the compile.
- Refuses during PIE. Specs live with the project (e.g. `Import/FX/*.json`).

API notes (UE 5.8): the toolset functions (`NiagaraToolset_System`) are `AICallable`, not BlueprintCallable, so `unreal.NiagaraToolset_System.x()` does not exist in Python; everything goes through `unreal.ToolsetRegistry.execute_tool("NiagaraToolsets.NiagaraToolset_System", "<Tool>", json)` (bare tool name; the result string is JSON-in-JSON). `GetStackIssues` / `GetSystemCompileState` complete on a later tick, so `build` polls them over several remote calls. The `NiagaraExt_*` structs are BlueprintInternalUseOnly (no Python fields): use the JSON. Helper module: `ue_niagara.py` (reloaded on every run).

## Writing scripts
`import unreal, ueh` - `ueh.load_level(path)` (no-op if already open), `ueh.actors(cls_regex, label_regex)`, `ueh.save_dirty()`, `ueh.on_tick(fn)` (fn(n) returns True when done; exceptions and runaway loops end the editor cleanly), `ueh.finish(ok, msg)`. `print()` output is returned; arguments via `--env K=V` -> `os.environ`.
Ready-made: `recipes/instances.py` (per-mesh instance counts + collision), `recipes/lighting.py` (read/set sun, sky, fog).

## Hard rules learned the expensive way
- Never call anything that force-updates/saves the landscape in a commandlet (it flattened the map once). Landscape height work only in a ticking editor with probe-value verification.
- Do not delete files; destroy actors through the editor and save.
- Verify results by reading state back (instance counts, collision, probes), not by trusting a log line.
- Keep output small: `--lines N`, `ue log --errors`.
- On PIE actors, `set_editor_property(name, value, unreal.PropertyAccessChangeNotifyMode.NEVER)`: the default notify reruns the Blueprint construction script and recreates its components (runtime state lost).

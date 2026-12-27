"""ue_niagara - Niagara inspect/build inside the editor, behind `ue niagara`.

Runs in the editor's Python. Everything goes through UE 5.8's NiagaraToolsets plugin (NiagaraToolset_System, a JSON
tool layer over UNiagaraExternalEditUtilities): its functions are AICallable UFUNCTIONs, not BlueprintCallable, so
Python can't call them directly; unreal.ToolsetRegistry.execute_tool(toolset, tool, json) can. Synchronous tools
complete inside the call; the diagnostics ones (GetStackIssues, GetSystemCompileState) finish on a later tick, so
the CLI starts them in one remote call and polls in the next ones (op issues_start / issues_poll).

Reference shape every tool takes: {system:{refPath}, emitterName, scriptName, moduleName, rendererIndex, inputNameStack}
  scriptName  EmitterSpawnScript | EmitterUpdateScript | ParticleSpawnScript | ParticleUpdateScript (+ System*)
  moduleName  the stack's function name (InitializeParticle, SpawnRate, ScaleColor, ...), see `ue niagara inspect`
  inputNameStack  [input] or [input, child, ...] down a dynamic-input chain; input names as shown ("Lifetime Min")
"""
import json
import re

import unreal

TS = "NiagaraToolsets.NiagaraToolset_System"
SCRIPTS = ["EmitterSpawnScript", "EmitterUpdateScript", "ParticleSpawnScript", "ParticleUpdateScript"]
SCRIPT_ALIAS = {"emitterspawn": "EmitterSpawnScript", "emitterupdate": "EmitterUpdateScript", "particlespawn": "ParticleSpawnScript",
                "particleupdate": "ParticleUpdateScript", "systemspawn": "SystemSpawnScript", "systemupdate": "SystemUpdateScript"}
TOPO_KEY = {"EmitterSpawnScript": "emitterSpawnScript", "EmitterUpdateScript": "emitterUpdateScript",
            "ParticleSpawnScript": "particleSpawnScript", "ParticleUpdateScript": "particleUpdateScript"}
RENDERER_CLASSES = {"sprite": "/Script/Niagara.NiagaraSpriteRendererProperties", "mesh": "/Script/Niagara.NiagaraMeshRendererProperties",
                    "ribbon": "/Script/Niagara.NiagaraRibbonRendererProperties", "light": "/Script/Niagara.NiagaraLightRendererProperties"}
TYPE_STRUCT = {"float": "/Script/Niagara.NiagaraFloat", "int": "/Script/Niagara.NiagaraInt32", "bool": "/Script/Niagara.NiagaraBool",
               "vec2": "/Script/CoreUObject.Vector2f", "vec3": "/Script/CoreUObject.Vector3f", "vec4": "/Script/CoreUObject.Vector4f",
               "color": "/Script/CoreUObject.LinearColor", "position": "/Script/Niagara.NiagaraPosition", "quat": "/Script/CoreUObject.Quat4f"}
# literal JSON payload per value struct (tail of the struct path)
FIELDS = {"NiagaraFloat": ["value"], "NiagaraInt32": ["value"], "NiagaraBool": ["value"], "Vector2f": ["x", "y"], "Vector3f": ["x", "y", "z"],
          "NiagaraPosition": ["x", "y", "z"], "Vector4f": ["x", "y", "z", "w"], "Quat4f": ["x", "y", "z", "w"], "LinearColor": ["r", "g", "b", "a"]}
RANDOM_DI = {"NiagaraFloat": "RandomRangeFloat", "NiagaraInt32": "RandomRangeInt", "Vector2f": "RandomRangeVector2D",
             "Vector3f": "RandomRangeVector", "NiagaraPosition": "RandomRangeVector", "LinearColor": "RandomRangeLinearColor"}


class NiagaraError(RuntimeError):
    pass


# ---------------------------------------------------------------- tool layer
def tool(name, **args):
    r = unreal.ToolsetRegistry.execute_tool(TS, name, json.dumps(args))
    if not r.is_complete:
        return r                       # async result: caller polls
    if r.error:
        raise NiagaraError(f"{name}: {r.error.strip()}")
    v = r.get_value_as_json_string()
    if not v:
        return None
    v = json.loads(v)
    if isinstance(v, str):             # the string result carries the tool's JSON
        v = json.loads(v) if v else None
    return v.get("returnValue", v) if isinstance(v, dict) else v


def obj(path):
    return {"refPath": object_path(path)}


def object_path(p):
    """/Game/X/NS_A -> /Game/X/NS_A.NS_A (leaves Class paths and already-qualified paths alone)."""
    if not p or "." in p.rsplit("/", 1)[-1] or p.startswith("/Script/"):
        return p
    return f"{p}.{p.rsplit('/', 1)[-1]}"


def ref(system, emitter="", script="", module="", renderer=-1, inputs=()):
    return {"system": obj(system), "emitterName": emitter or "", "scriptName": script or "", "moduleName": module or "",
            "rendererIndex": renderer, "inputNameStack": list(inputs)}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def tail(p):
    return (p or "").rsplit(".", 1)[-1].rsplit("/", 1)[-1]


def type_path(t):
    return ((t or {}).get("classStructOrEnum") or {}).get("refPath", "")


def script_name(s):
    return SCRIPT_ALIAS.get(norm(s).replace("script", ""), s)


# ---------------------------------------------------------------- value formatting (read side)
def fmt_num(x):
    return f"{x:.4g}" if isinstance(x, float) else str(x)


def fmt_value(v):
    """FNiagaraExt_StackInputValue JSON -> short text."""
    if not v:
        return "?"
    st = tail((v.get("struct") or {}).get("refPath"))
    p = v.get("value") or {}
    if st in FIELDS:
        vals = [p.get(k) for k in FIELDS[st]]
        if st == "NiagaraBool":
            return "true" if vals[0] else "false"
        return fmt_num(vals[0]) if len(vals) == 1 else "(" + ", ".join(fmt_num(x) for x in vals) + ")"
    if st.endswith("_Enum"):
        return f"{p.get('displayName') or p.get('enumName')}"
    if st.endswith("_Linked"):
        return "-> " + str((p.get("linkedVariable") or {}).get("name"))
    if st.endswith("_HlslExpression"):
        return "hlsl: " + str(p.get("hlslExpression"))
    if st.endswith("_DynamicInput"):
        return "dynamic: " + tail((p.get("dynamicInputAsset") or {}).get("refPath"))
    if st.endswith("_DataInterface"):
        try:
            props = json.loads(p.get("propertyValues") or "{}")
        except Exception:
            props = {}
        keys = ", ".join(list(props)[:4])
        return f"data interface {{{keys}{', ...' if len(props) > 4 else ''}}}"
    if st.endswith("_Unsupported"):
        return "(unsupported)"
    return f"{st}: {json.dumps(p)[:80]}"


# ---------------------------------------------------------------- read
def summary(path):
    return tool("GetSystemSummary", system=obj(path))


def topology(path, emitter):
    return tool("GetEmitterTopology", emitterRef=ref(path, emitter))


def input_values(path, emitter):
    return tool("GetEmitterInputValues", emitterRef=ref(path, emitter)) or []


def module_values(path, emitter, script, module):
    v = tool("GetModuleInputValues", moduleRef=ref(path, emitter, script, module)) or {}
    return {i["name"]: i.get("value") for i in v.get("inputs", [])}


def renderer_data(path, emitter, index):
    v = tool("GetRendererData", rendererRef=ref(path, emitter, renderer=index)) or {}
    return json.loads(v.get("propertyValues") or "{}")


def emitter_data(path, emitter):
    v = tool("GetEmitterData", emitterRef=ref(path, emitter)) or {}
    return json.loads(v.get("propertyValues") or "{}")


def system_data(path):
    v = tool("GetSystemData", system=obj(path)) or {}
    return json.loads(v.get("propertyValues") or "{}")


def user_variables(path):
    v = tool("GetUserVariables", system=obj(path)) or {}
    return v.get("userVariables", [])


def chain_text(c, depth=0):
    """FNiagaraExt_DynamicInputChain JSON -> 'RandomRangeFloat(Minimum=0.5, Maximum=1)'."""
    c = c.get("value", c) if "struct" in c else c
    v = c.get("value") or {}
    st = tail((v.get("struct") or {}).get("refPath"))
    if st.endswith("_DynamicInput") and depth < 4:
        kids = [k.get("value", k) for k in c.get("inputs", [])]
        args = ", ".join(f"{k.get('name')}={chain_text(k, depth + 1)}" for k in kids if k.get("bIsVisible", True))
        return f"{tail((v.get('value') or {}).get('dynamicInputAsset', {}).get('refPath'))}({args})"
    return fmt_value(v)


def dynamic_text(path, emitter, script, module, name):
    try:
        return chain_text(tool("GetDynamicInputChain", stackInputRef=ref(path, emitter, script, module, inputs=[name])) or {})
    except NiagaraError as e:
        return f"dynamic (chain unreadable: {e})"


def fmt_uservar(u):
    return f"{u.get('name')} : {tail(type_path(u.get('type')))} = {fmt_value(u.get('defaultValue'))}"


SPRITE_KEYS = ["Material", "SubImageSize", "bSubImageBlend", "Alignment", "FacingMode", "SortMode", "SourceMode", "bIsEnabled"]


def inspect(path, emitter_filter=None, all_inputs=False, as_json=False, out_file=None):
    path = object_path(path)
    if unreal.load_asset(path) is None:
        raise NiagaraError(f"no Niagara system at {path}")
    s = summary(path)
    sd = system_data(path)
    out = {"system": path, "user_parameters": s.get("userVariables", []), "emitters": [],
           "system_properties": {k: sd.get(k) for k in ("WarmupTime", "bFixedBounds", "bDeterminism", "EffectType", "MaxPoolSize") if k in sd}}
    for e in s.get("emitters", []):
        name = e["emitterName"]
        if emitter_filter and norm(emitter_filter) != norm(name):
            continue
        topo = topology(path, name)
        vals = {(m["moduleName"]): {i["name"]: i.get("value") for i in m.get("inputs", [])} for m in input_values(path, name)}
        ed = emitter_data(path, name)
        em = {"name": name, "enabled": e.get("bEnabled"), "sim_target": e.get("simTarget"),
              "properties": {k: ed.get(k) for k in ("bLocalSpace", "SimTarget", "CalculateBoundsMode", "FixedBounds", "bDeterminism") if k in ed},
              "scripts": {}, "renderers": []}
        for sc in SCRIPTS:
            mods = []
            for m in topo[TOPO_KEY[sc]]["modules"]:
                mv = vals.get(m["moduleName"], {})
                ins = []
                for i in m.get("inputs", []):
                    if not all_inputs and not i.get("bIsVisible", True):
                        continue
                    ins.append({"name": i["name"], "type": tail(type_path(i.get("type"))), "editable": i.get("bIsEditable"),
                                "static_switch": i.get("bIsStaticSwitch"), "dynamic": i.get("bIsDynamic"), "value": mv.get(i["name"])})
                    if i.get("bIsDynamic") and i.get("bIsVisible", True):
                        ins[-1]["dynamic_chain"] = dynamic_text(path, name, sc, m["moduleName"], i["name"])
                mods.append({"module": m["moduleName"], "enabled": m.get("enabled"), "script": (m.get("moduleScript") or {}).get("refPath"),
                             "set_parameters": m.get("bIsSetParametersModule"), "inputs": ins})
            em["scripts"][sc] = mods
        for r in topo.get("renderers", []):
            rd = renderer_data(path, name, r["rendererIndex"])
            em["renderers"].append({"index": r["rendererIndex"], "class": tail(r["rendererClass"]["refPath"]),
                                    "properties": rd if as_json else {k: rd.get(k) for k in SPRITE_KEYS if k in rd}})
        out["emitters"].append(em)
    if as_json:
        if out_file:
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(out, f, indent=1)
        else:
            print(json.dumps(out, indent=1))
        return out
    print(f"system {path}")
    for k, v in out["system_properties"].items():
        print(f"  {k} = {v}")
    print("user parameters:" + ("" if out["user_parameters"] else " none"))
    for u in out["user_parameters"]:
        print("  " + fmt_uservar(u))
    for em in out["emitters"]:
        print(f"\nemitter {em['name']}  [{em['sim_target']}{'' if em['enabled'] else ', DISABLED'}]  " +
              ", ".join(f"{k}={v}" for k, v in em["properties"].items() if k != "FixedBounds"))
        for sc, mods in em["scripts"].items():
            print(f"  {sc}")
            for m in mods:
                print(f"    {m['module']}{'' if m['enabled'] else '  (disabled)'}  <{tail(m['script'])}>")
                for i in m["inputs"]:
                    flags = ("S" if i["static_switch"] else "") + ("" if i["editable"] else "-")
                    print(f"      {i['name']} [{i['type']}{(' ' + flags) if flags else ''}] = {i.get('dynamic_chain') or fmt_value(i['value'])}")
        for r in em["renderers"]:
            p = r["properties"]
            mat = (p.get("Material") or {}).get("refPath") if isinstance(p.get("Material"), dict) else p.get("Material")
            sub = p.get("SubImageSize")
            print(f"  renderer {r['index']} {r['class']}: material={mat}" + (f" subimage={sub.get('x')}x{sub.get('y')} blend={p.get('bSubImageBlend')}" if sub else "") +
                  (f" align={p.get('Alignment')} facing={p.get('FacingMode')} sort={p.get('SortMode')}" if "Alignment" in p else ""))
    return out


# ---------------------------------------------------------------- write helpers
class Build:
    def __init__(self, spec, dry_run=False):
        self.spec = spec
        self.dry = dry_run
        self.path = object_path(spec["system"])
        self.log = []
        self.warnings = []
        self._di_cache = {}

    def note(self, s):
        self.log.append(s)
        print(s)

    def warn(self, s):
        self.warnings.append(s)
        print("  ! " + s)

    # -- system
    def ensure_system(self):
        pkg = self.path.split(".")[0]
        folder, name = pkg.rsplit("/", 1)
        sysobj = unreal.load_asset(self.path)
        if sysobj is not None:
            self.note(f"= system {pkg} (exists)")
            return sysobj, False
        if self.dry:
            self.note(f"+ system {pkg} (would create)")
            return None, True
        tmpl = self.spec.get("template_system")
        if tmpl:
            tool("CreateNiagaraSystem", assetName=name, assetPath=folder, templateSystem=obj(tmpl))
        else:
            # an empty system: the toolset insists on a template, the factory doesn't (automated create skips its dialog)
            unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, unreal.NiagaraSystem, unreal.NiagaraSystemFactoryNew())
        sysobj = unreal.load_asset(self.path)
        if sysobj is None:
            raise NiagaraError(f"could not create {pkg}")
        self.note(f"+ system {pkg}" + (f" (from {tmpl})" if tmpl else " (empty)"))
        return sysobj, True

    def emitter_names(self):
        return [e["emitterName"] for e in summary(self.path).get("emitters", [])]

    # -- inputs
    def input_topology(self, emitter, script, module, stack):
        return tool("GetStackInputTopology", stackInputRef=ref(self.path, emitter, script, module, inputs=stack))

    def resolve_input(self, emitter, script, module, name, topo_inputs):
        n = norm(name)
        for i in topo_inputs:
            if i["name"] == name or norm(i["name"]) == n:
                return i["name"]
        names = [i["name"] for i in topo_inputs]
        raise NiagaraError(f"{emitter}/{script}/{module}: no input '{name}'. Inputs: {names}")

    def dynamic_asset(self, type_struct, short):
        key = (type_struct, short)
        if key not in self._di_cache:
            lst = tool("GetAvailableDynamicInputs", type={"classStructOrEnum": {"refPath": type_struct}}) or []
            hit = next((d["refPath"] for d in lst if norm(tail(d["refPath"])) == norm(short)), None)
            self._di_cache[key] = hit
            if not hit:
                raise NiagaraError(f"no dynamic input '{short}' for {tail(type_struct)}; available: {sorted(tail(d['refPath']) for d in lst)[:40]}")
        return self._di_cache[key]

    def literal(self, tpath, v):
        st = tail(tpath)
        if st not in FIELDS:
            raise NiagaraError(f"can't write a literal {v!r} into a {st} input (use {{'hlsl': ...}}, {{'link': ...}}, {{'dynamic': ...}}, {{'di': ...}})")
        keys = FIELDS[st]
        if st == "NiagaraBool":
            val = {"value": -1 if v else 0}
        elif len(keys) == 1:
            if isinstance(v, (list, tuple)):
                raise NiagaraError(f"{st} input takes a number, got {v!r}")
            val = {"value": int(round(v)) if st == "NiagaraInt32" else float(v)}
        else:
            vv = list(v) if isinstance(v, (list, tuple)) else [v] * len(keys)
            if st == "LinearColor" and len(vv) == 3:
                vv.append(1.0)
            if len(vv) != len(keys):
                raise NiagaraError(f"{st} input needs {len(keys)} numbers, got {v!r}")
            val = dict(zip(keys, [float(x) for x in vv]))
        return {"struct": {"refPath": tpath}, "value": val}

    def set_raw(self, emitter, script, module, stack, payload):
        return tool("SetStackInputData", stackInputRef=ref(self.path, emitter, script, module, inputs=stack), inputData=payload)

    def set_enum(self, emitter, script, module, stack, current, want):
        """Enum inputs: user-defined Niagara enums are NewEnumeratorN internally; match the display name by trying them."""
        cur = (current or {}).get("value") or {}
        enum_path = (cur.get("enum") or {}).get("refPath")
        if not enum_path:
            raise NiagaraError(f"{'/'.join(stack)}: not an enum input")
        prefix = tail(enum_path)
        w = norm(want)
        if w in (norm(cur.get("displayName")), norm(cur.get("enumName")), norm(str(cur.get("enumName", "")).split("::")[-1])):
            return cur.get("displayName"), False
        if "::" in str(want) or str(want).startswith("NewEnumerator"):
            cands = [want if "::" in want else f"{prefix}::{want}"]
        else:
            cands = [f"{prefix}::NewEnumerator{i}" for i in range(24)]
        seen = []
        for c in cands:
            try:
                got = self.set_raw(emitter, script, module, stack, {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_Enum"},
                                                                   "value": {"enum": {"refPath": enum_path}, "enumName": c, "displayName": ""}})
            except NiagaraError:
                break
            dn = ((got or {}).get("value") or {}).get("displayName", "")
            if not dn or dn in seen:
                break
            seen.append(dn)
            if norm(dn) == w or norm(c) == w or len(cands) == 1:
                return dn, True
        # restore
        self.set_raw(emitter, script, module, stack, current)
        raise NiagaraError(f"{'/'.join(stack)}: enum value '{want}' not found; options: {seen}")

    def set_input(self, emitter, script, module, stack, value, depth=0):
        """Set one input from a spec value. stack: resolved input names down a dynamic chain."""
        topo = self.input_topology(emitter, script, module, stack) or {}
        tpath = type_path(topo.get("type"))
        before = tool("GetStackInputData", stackInputRef=ref(self.path, emitter, script, module, inputs=stack))
        where = f"{emitter}/{script}/{module}." + " > ".join(stack)
        if not topo.get("bIsEditable", True) and not (isinstance(value, dict) and value.get("force")):
            self.warn(f"{where}: not editable now (gated by a static switch / edit condition set later or earlier?) - trying anyway")
        if isinstance(value, dict):
            k = set(value) - {"inputs", "type", "force"}
            if "hlsl" in value:
                payload = {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_HlslExpression"}, "value": {"hlslExpression": value["hlsl"]}}
            elif "link" in value:
                lt = TYPE_STRUCT.get(value.get("type"), value.get("type")) or tpath
                payload = {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_Linked"},
                           "value": {"linkedVariable": {"name": value["link"], "type": {"classStructOrEnum": {"refPath": lt}}}}}
            elif "enum" in value:
                dn, changed = self.set_enum(emitter, script, module, stack, before, value["enum"])
                self.note(f"  ~ {where} = {dn}" + ("" if changed else " (unchanged)"))
                return
            elif "random" in value:
                lo, hi = value["random"]
                di = self.dynamic_asset(tpath, RANDOM_DI.get(tail(tpath), "UniformRangedFloat"))
                return self.set_input(emitter, script, module, stack, {"dynamic": di, "inputs": {"Minimum": lo, "Maximum": hi}}, depth)
            elif "dynamic" in value:
                di = value["dynamic"]
                di = object_path(di) if di.startswith("/") else self.dynamic_asset(tpath, di)
                payload = {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_DynamicInput"}, "value": {"dynamicInputAsset": {"refPath": di}}}
                cur = ((before or {}).get("value") or {}).get("dynamicInputAsset", {}).get("refPath")
                if cur == di and not self.dry:      # same dynamic input: keep it (re-setting would reset its children)
                    self.note(f"  = {where}: dynamic {tail(di)}")
                    payload = None
            elif "di" in value:
                payload = {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_DataInterface"},
                           "value": {"propertyValues": json.dumps(value["di"])}}
            elif "struct" in value:            # raw FNiagaraExt_StackInputValue JSON, as inspect --json prints it
                payload = value
            else:
                raise NiagaraError(f"{where}: unknown value form {sorted(k)} (use hlsl / link / enum / random / dynamic / di / struct)")
        else:
            if tail(tpath).startswith("ENiagara") or (before and tail(before.get("struct", {}).get("refPath")).endswith("_Enum")):
                dn, changed = self.set_enum(emitter, script, module, stack, before, value)
                self.note(f"  ~ {where} = {dn}" + ("" if changed else " (unchanged)"))
                return
            payload = self.literal(tpath, value)
        if self.dry:
            self.note(f"  ~ {where}: {fmt_value(before)} -> {fmt_value(payload)} (dry run)")
            return
        if payload is not None and _same(before, payload):
            self.note(f"  = {where}: {fmt_value(before)}")
            payload = None
        if payload is not None:
            after = self.set_raw(emitter, script, module, stack, payload)
            self.note(f"  ~ {where}: {fmt_value(before)} -> {fmt_value(after)}")
        if isinstance(value, dict) and value.get("inputs"):
            children = (self.input_topology(emitter, script, module, stack) or {})
            chain = tool("GetDynamicInputChain", stackInputRef=ref(self.path, emitter, script, module, inputs=stack)) or {}
            kids = [c.get("value", c) for c in chain.get("value", chain).get("inputs", [])] if isinstance(chain, dict) else []
            kid_names = [c.get("name") for c in kids if isinstance(c, dict)]
            for cname, cval in value["inputs"].items():
                hit = next((n for n in kid_names if n == cname or norm(n) == norm(cname)), None)
                if not hit:
                    raise NiagaraError(f"{where}: dynamic input has no child '{cname}'. Children: {kid_names}")
                self.set_input(emitter, script, module, stack + [hit], cval, depth + 1)

    # -- one emitter
    def build_emitter(self, es, existing):
        name = es["name"]
        if name in existing:
            self.note(f"= emitter {name}")
        else:
            src = es.get("template") or es.get("emitter")
            if not src:
                raise NiagaraError(f"emitter {name}: new emitters need 'template' (an emitter asset, or or 'template_system' for the whole system)")
            if ":" in src:
                # AddEmitter keeps the template as the new emitter's parent; a system's embedded emitter is a private
                # object of that system's package, so the result can't be saved ("Illegal reference to private object")
                raise NiagaraError(f"emitter {name}: '{src}' - copying an emitter out of another system isn't supported (the copy "
                                   "keeps a private reference and the system won't save). Use an emitter asset as template, "
                                   "or build from that system with 'template_system'.")
            else:
                tmpl = object_path(src)
            if self.dry:
                self.note(f"+ emitter {name} from {tmpl} (dry run: the rest of this emitter is not checked)")
                return
            tool("AddEmitter", system=obj(self.path), templateEmitter={"refPath": tmpl}, emitterName=name)
            self.note(f"+ emitter {name} from {tmpl}")
        if self.dry and name not in existing:
            return
        if es.get("properties"):
            props = dict(es["properties"])
            if not self.dry:
                tool("SetEmitterData", emitter=ref(self.path, name), emitterData={"propertyValues": json.dumps(props)})
            self.note(f"  ~ {name} properties: " + ", ".join(f"{k}={v}" for k, v in props.items()))
        topo = topology(self.path, name)

        def mods(script):
            return topo[TOPO_KEY[script]]["modules"]

        def find_module(script, mname, must=True):
            for m in mods(script):
                if m["moduleName"] == mname or norm(m["moduleName"]) == norm(mname) or norm(tail((m.get("moduleScript") or {}).get("refPath"))) == norm(mname):
                    return m
            if must:
                raise NiagaraError(f"{name}/{script}: no module '{mname}'. Modules: {[m['moduleName'] for m in mods(script)]}")
            return None

        for rm in es.get("remove_modules", []):
            script, mname = script_name(rm[0]), rm[1]
            m = find_module(script, mname, must=False)
            if m is None:
                self.note(f"  = {name}/{script}/{mname} already absent")
                continue
            if not self.dry:
                tool("RemoveModule", moduleToRemove=ref(self.path, name, script, m["moduleName"]))
            self.note(f"  - module {name}/{script}/{m['moduleName']}")
        for am in es.get("add_modules", []):
            script = script_name(am["script"])
            asset = object_path(am["module"])
            already = next((m for m in mods(script) if (m.get("moduleScript") or {}).get("refPath") == asset), None)
            if already and not am.get("allow_duplicate"):
                self.note(f"  = module {name}/{script}/{already['moduleName']} present")
                continue
            after = find_module(script, am["after"])["moduleName"] if am.get("after") else ""
            if not self.dry:
                t = tool("AddModule", moduleLocationRef=ref(self.path, name, script, after), moduleAsset={"refPath": asset})
                self.note(f"  + module {name}/{script}/{(t or {}).get('moduleName', tail(asset))}" + (f" after {after}" if after else ""))
            else:
                self.note(f"  + module {name}/{script}/{tail(asset)} (dry run)")
        if not self.dry and (es.get("remove_modules") or es.get("add_modules")):
            topo = topology(self.path, name)
        for key, enabled in (("disable_modules", False), ("enable_modules", True)):
            for dm in es.get(key, []):
                script = script_name(dm[0])
                m = find_module(script, dm[1])
                if m.get("enabled") != enabled:
                    if not self.dry:
                        tool("SetModuleEnabled", moduleRef=ref(self.path, name, script, m["moduleName"]), bEnabled=enabled)
                    self.note(f"  ~ module {name}/{script}/{m['moduleName']} {'enabled' if enabled else 'disabled'}")
        # inputs: {"Script/Module": {"Input": value, ...}} in order (static switches first, then what they reveal)
        for key, inputs in (es.get("inputs") or {}).items():
            parts = key.split("/")
            if len(parts) != 2:
                raise NiagaraError(f"emitter {name}: inputs key '{key}' must be 'Script/Module' (e.g. 'ParticleSpawn/InitializeParticle')")
            script = script_name(parts[0])
            m = find_module(script, parts[1])
            for iname, val in inputs.items():
                mt = tool("GetModuleTopology", moduleRef=ref(self.path, name, script, m["moduleName"])) or {}
                real = self.resolve_input(name, script, m["moduleName"], iname, mt.get("inputs", []))
                try:
                    self.set_input(name, script, m["moduleName"], [real], val)
                except NiagaraError as e:
                    if self.spec.get("strict", True):
                        raise
                    self.warn(str(e))
        # renderers
        for i, rs in enumerate(es.get("renderers", [])):
            idx = rs.get("index", i)
            rcls = RENDERER_CLASSES.get(str(rs.get("class", "sprite")).lower(), rs.get("class"))
            have = [r for r in topo.get("renderers", [])]
            if rs.get("remove"):
                if idx < len(have) and not self.dry:
                    tool("RemoveRenderer", rendererToRemove=ref(self.path, name, renderer=idx))
                self.note(f"  - renderer {name}[{idx}]")
                topo = topology(self.path, name)
                continue
            if idx >= len(have):
                if self.dry:
                    self.note(f"  + renderer {name}[{idx}] {tail(rcls)} (dry run)")
                    continue
                t = tool("AddRenderer", newRendererLocation=ref(self.path, name), rendererClass={"refPath": rcls})
                idx = (t or {}).get("rendererIndex", idx)
                self.note(f"  + renderer {name}[{idx}] {tail(rcls)}")
                topo = topology(self.path, name)
            props = dict(rs.get("properties", {}))
            if rs.get("material"):
                props["Material"] = {"refPath": object_path(rs["material"])}
            if rs.get("subimage"):
                props["SubImageSize"] = {"x": float(rs["subimage"][0]), "y": float(rs["subimage"][1])}
            if props:
                before = renderer_data(self.path, name, idx) if not self.dry or idx < len(have) else {}
                if not self.dry:
                    tool("SetRendererData", renderer=ref(self.path, name, renderer=idx), rendererData={"propertyValues": json.dumps(props)})
                after = renderer_data(self.path, name, idx) if not self.dry else props
                for k in props:
                    if before.get(k) != after.get(k) or self.dry:
                        self.note(f"  ~ renderer {name}[{idx}].{k}: {short(before.get(k))} -> {short(after.get(k))}")
                    elif not self.dry and after.get(k) != props[k] and not _same(after.get(k), props[k]):
                        self.warn(f"renderer {name}[{idx}].{k} did not take {props[k]} (is {after.get(k)})")

    def check_assets(self):
        paths = [self.spec.get("template_system")]
        for es in self.spec.get("emitters", []):
            t = es.get("template") or es.get("emitter") or ""
            paths.append(t.split(":", 1)[0])
            paths += [am.get("module") for am in es.get("add_modules", [])]
            paths += [rs.get("material") for rs in es.get("renderers", [])]
        missing = [p for p in paths if p and unreal.load_asset(object_path(p)) is None]
        for p in missing:
            self.warn(f"missing asset {p}")
        if missing:
            raise NiagaraError(f"{len(missing)} referenced assets don't exist")
        self.note(f"  {len([p for p in paths if p])} referenced assets found")

    # -- whole spec
    def run(self):
        sysobj, created = self.ensure_system()
        if sysobj is None and self.dry:
            self.note("(dry run of a new system: only the referenced assets are checked; module/input names are checked on a real build)")
            for es in self.spec.get("emitters", []):
                self.note(f"+ emitter {es['name']} from {es.get('template') or es.get('emitter')}")
            self.check_assets()
            return
        if self.dry:
            self.check_assets()
        existing = self.emitter_names()
        want = [e["name"] for e in self.spec.get("emitters", [])]
        if self.spec.get("rebuild"):
            for n in existing:
                if not self.dry:
                    tool("RemoveEmitter", emitterToRemove=ref(self.path, n))
                self.note(f"- emitter {n} (rebuild)")
            existing = [] if not self.dry else existing
        elif self.spec.get("remove_other_emitters"):
            for n in [x for x in existing if x not in want]:
                if not self.dry:
                    tool("RemoveEmitter", emitterToRemove=ref(self.path, n))
                self.note(f"- emitter {n}")
        if self.spec.get("system_properties"):
            if not self.dry:
                tool("SetSystemData", system=obj(self.path), systemData={"propertyValues": json.dumps(self.spec["system_properties"])})
            self.note("~ system properties: " + ", ".join(f"{k}={v}" for k, v in self.spec["system_properties"].items()))
        if self.spec.get("user_parameters"):
            vars_ = []
            for u in self.spec["user_parameters"]:
                t = u.get("type", "float")
                tp = TYPE_STRUCT.get(t, t)
                nm = u["name"] if u["name"].startswith("User.") else "User." + u["name"]
                vars_.append({"name": nm, "type": {"classStructOrEnum": {"refPath": tp}}, "description": u.get("description", ""),
                              "defaultValue": self.literal(tp, u.get("value", 0))})
            if not self.dry:
                tool("AddUserVariables", system=obj(self.path), variablesToAdd=vars_)
            self.note("~ user parameters: " + ", ".join(f"{v['name']}={u.get('value', 0)}" for v, u in zip(vars_, self.spec["user_parameters"])))
        for es in self.spec.get("emitters", []):
            self.build_emitter(es, existing)


def short(v):
    if isinstance(v, dict) and set(v) == {"refPath"}:
        return v["refPath"]
    s = json.dumps(v) if not isinstance(v, str) else v
    return s if len(s) < 90 else s[:87] + "..."


def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return {k: _num(v) for k, v in x.items()} if isinstance(x, dict) else [_num(v) for v in x] if isinstance(x, list) else x
    return round(float(x), 5)


def _same(a, b):
    try:
        return json.dumps(_num(a), sort_keys=True) == json.dumps(_num(b), sort_keys=True)
    except Exception:
        return False


def build(spec, dry_run=False, save=True):
    if not dry_run and unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world():
        raise NiagaraError("PIE is running: stop it before building Niagara systems (asset edits during PIE are unsafe)")
    b = Build(spec, dry_run)
    b.run()
    if dry_run:
        print(f"dry run: {len(b.log)} steps, nothing changed")
        return b
    sysobj = unreal.load_asset(b.path)
    if save and sysobj is not None:
        ok = unreal.EditorAssetLibrary.save_loaded_asset(sysobj, False)
        print(("saved " if ok else "SAVE FAILED ") + b.path.split(".")[0])
    print(f"{len(b.log)} steps" + (f", {len(b.warnings)} warnings" if b.warnings else ""))
    return b


# ---------------------------------------------------------------- diagnostics (async; polled by the CLI)
_PENDING = {}


def issues_start(path):
    r = unreal.ToolsetRegistry.execute_tool(TS, "GetStackIssues", json.dumps({"system": obj(path)}))
    _PENDING["issues"] = (r, object_path(path))
    print("started")


def issues_poll():
    r, path = _PENDING.get("issues", (None, None))
    if r is None:
        print("ISSUES none pending")
        return
    if not r.is_complete:
        print("PENDING")
        return
    _PENDING.pop("issues", None)
    if r.error:
        print("ISSUES_ERRORS stack issue query failed:", r.error)
        return
    v = json.loads(r.get_value_as_json_string() or "null")
    if isinstance(v, str):
        v = json.loads(v)
    v = v.get("returnValue", v) if isinstance(v, dict) else {}
    issues = [i for i in v.get("issues", []) if not i.get("bIsDismissed")]
    ne, nw = v.get("numErrors", 0), v.get("numWarnings", 0)
    print(f"stack issues for {path.split('.')[0]}: {ne} errors, {nw} warnings, {v.get('numInfos', 0)} infos")
    infos = [i for i in issues if i.get("severity") == "Info"]
    if infos:
        print(f"  infos: " + "; ".join(sorted({f"{i.get('stackDisplayPath')}: {i.get('shortDescription')}" for i in infos}))[:400])
    for i in [i for i in issues if i.get("severity") != "Info"]:
        fixes = "; ".join(f"fix: {f.get('description')}" for f in i.get("fixes", []) if f.get("style") == "Fix")
        print(f"  [{i.get('severity')}] {i.get('stackDisplayPath')}: {i.get('shortDescription')} - {' '.join(str(i.get('longDescription', '')).split())[:240]}" + (f"  ({fixes})" if fixes else ""))
    if ne:
        print("ISSUES_ERRORS")


def main(args):
    op = args["op"]
    try:
        if op == "inspect":
            inspect(args["path"], args.get("emitter"), args.get("all_inputs"), args.get("json"), args.get("out"))
        elif op == "build":
            build(args["spec"], args.get("dry_run"), args.get("save", True))
        elif op == "issues_start":
            issues_start(args["path"])
        elif op == "issues_poll":
            issues_poll()
        else:
            raise NiagaraError(f"unknown op {op}")
    except NiagaraError as e:
        print(f"ERROR niagara: {e}")
        raise SystemExit(1)

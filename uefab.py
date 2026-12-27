"""ue fab - Fab marketplace from the command line (search, info, library, add to the open project).

How it works (see README "Fab"):
  * Auth: the engine Fab plugin's EOS access token, read from the OPEN editor through Python Remote
    Execution in eval mode (the value comes back over the socket, is never printed, logged or written
    to disk, and lives only in this process).
  * fab.com /i/ (site API: search, listing, formats, file download-info) sits behind a Cloudflare
    challenge for anonymous clients; requests that carry the Bearer token get through.
  * fab.com /e/ (launcher API, no Cloudflare): /e/accounts/<id>/ue/library (owned items, the same call
    the Fab plugin's "My Folder" makes) and POST /e/artifacts/<artifactId>/manifest (signed BuildPatch
    manifest URL + CDN base URLs for the "unreal-engine" format).
  * Install: the UECliFab editor plugin (plugin/UECliFab, `ue fab setup`) calls the Fab plugin's own
    UFabBrowserApi::AddToProject / InstallToProject via reflection, i.e. exactly what the Fab tab does:
    packs -> <Project>/Content/<Pack>, fbx/gltf -> /Game/Fab/<Name>, Megascans -> /Game/Fab/Megascans/...
  * Claiming a free item (accepting its license) is never automated: unowned items are reported with
    the listing URL to claim them in a browser.
"""
import ast
import base64
import json
import pathlib
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

U = None  # the ue module (set by register); read its globals at call time (PROJECT/LOG change with --project)
FAB = "https://www.fab.com"
UA = "UnrealEngine-FabPlugin/5 (ue-cli)"
_TOKEN = None  # in-memory only


class FabError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- editor bridge
def _live_eval(expr, timeout=8):
    """Evaluate one Python expression in the open editor and return its value (repr round-trip).
    Eval mode returns the value in the reply only: nothing is printed into the editor's output log."""
    live = U.Live(timeout=timeout)
    try:
        r = live.re.run_command(expr, unattended=True, exec_mode=live.r.MODE_EVAL_STATEMENT)
    finally:
        live.close()
    if not r.get("success"):
        raise FabError("editor: " + str(r.get("result"))[-400:])
    res = r.get("result")
    try:
        return ast.literal_eval(res)
    except Exception:
        return res


_HAS_HELPER = "hasattr(__import__('unreal'), 'UECliFabLibrary')"
_TOKEN_EXPR = ("(lambda u: u.UECliFabLibrary.get_auth_token() if hasattr(u, 'UECliFabLibrary') else "
               "u.get_default_object(u.load_class(None, '/Script/Fab.FabBrowserApi')).call_method('GetAuthToken'))(__import__('unreal'))")
_PIE_EXPR = "__import__('unreal').get_editor_subsystem(__import__('unreal').UnrealEditorSubsystem).get_game_world() is not None"


def _token(required=True):
    global _TOKEN
    if _TOKEN:
        return _TOKEN
    try:
        t = _live_eval(_TOKEN_EXPR)
    except ConnectionError as e:
        if not required:
            return None
        raise FabError(f"needs the open editor for the Fab login token ({e})", U.NO_EDITOR)
    if (not isinstance(t, str) or not t) and required:
        # The Fab plugin forgets its token on every editor restart and only tries its silent login (from the saved
        # Epic session) when a Fab tab opens: open one and wait a little before giving up.
        try:
            if _live_eval(_HAS_HELPER) and not _live_eval("__import__('unreal').UECliFabLibrary.open_fab_tab()"):
                print("fab: not logged in; trying the silent login (opened a Fab tab)...", file=sys.stderr)
                t0 = time.time()
                while time.time() - t0 < 25 and not (isinstance(t, str) and t):
                    time.sleep(2.5)
                    t = _live_eval(_TOKEN_EXPR)
        except (ConnectionError, FabError):
            pass
    if not isinstance(t, str) or not t:
        if not required:
            return None
        raise FabError("the editor's Fab plugin is not logged in (the silent login did not work): run `ue fab login --portal`", U.REFUSED)
    _TOKEN = t
    return t


def _claims(token):
    """Decode the JWT payload (no verification; only for the account id and expiry)."""
    try:
        jwt = token.split("~", 1)[-1]
        p = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:
        return {}


def _account_id(token):
    c = _claims(token)
    acct = c.get("sub") or c.get("account_id") or c.get("aid")
    if not acct:
        raise FabError("could not read the Epic account id from the Fab token")
    return acct


# ---------------------------------------------------------------- HTTP
def _http(method, url, token=None, body=None, timeout=30):
    s = urllib.parse.urlsplit(url)
    url = FAB + "/" + s.path.lstrip("/") + (f"?{s.query}" if s.query else "")  # always fab.com, also for a "next" link from a reply: the token goes along
    h = {"Accept": "application/json", "User-Agent": UA}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    path = s.path
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    if token:
        req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raw = e.read() or b""
        if e.code == 403 and (e.headers.get("cf-mitigated") == "challenge" or b"cf_challenge" in raw[:4000]):
            raise FabError(f"Cloudflare challenge on {path} (retry in a minute; anonymous requests are always challenged)", e.code)
        txt = raw[:300].decode("utf-8", "replace").strip()
        raise FabError(f"HTTP {e.code} {method} {path}: {txt}", e.code)
    except urllib.error.URLError as e:
        raise FabError(f"{method} {path}: {e.reason}")
    return json.loads(raw) if raw.strip() else {}


def _uid(s):
    m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", s or "", re.I)
    if not m:
        raise FabError(f"not a Fab listing id or URL: {s}", U.REFUSED)
    return m.group(0).lower()


def _engine_ver():
    m = re.search(r"UE_(\d+\.\d+)", str(U.ENGINE))
    return m.group(1) if m else "5.8"


def _vkey(v):
    m = re.search(r"(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _price(listing):
    sp = listing.get("startingPrice") or {}
    p = sp.get("price")
    if p is None:
        return "?"
    return "free" if float(p) == 0 else f"{p:g}{(' ' + sp['currencyCode']) if sp.get('currencyCode') else ''}"


def _formats(listing):
    return [f.get("assetFormatType", {}).get("code", "?") for f in listing.get("assetFormats") or []]


def _ue_specs(listing):
    for f in listing.get("assetFormats") or []:
        if f.get("assetFormatType", {}).get("code") == "unreal-engine":
            return f.get("technicalSpecs") or {}
    return {}


def _ue_versions(listing):
    return sorted({v.replace("UE_", "") for v in _ue_specs(listing).get("unrealEngineEngineVersions") or []}, key=_vkey)


def _seller(listing):
    u = listing.get("user") or {}
    return u.get("sellerName") or u.get("profileUrl", "").rsplit("/", 1)[-1] or "?"


def _listing_url(uid):
    return f"{FAB}/listings/{uid}"


# ---------------------------------------------------------------- library
def _library(token):
    acct = _account_id(token)
    items, cursor = [], None
    for _ in range(50):
        q = "count=100" + (f"&cursor={urllib.parse.quote(chr(34) + cursor + chr(34))}" if cursor else "")
        d = _http("GET", f"/e/accounts/{acct}/ue/library?{q}", token)
        items += d.get("results") or []
        cursor = (d.get("cursors") or {}).get("next")
        if not cursor:
            break
    for it in items:
        m = re.search(r"/listings/([0-9a-f-]{36})", it.get("url") or "")
        it["_uid"] = m.group(1) if m else None
    return items


def _find_owned(token, uid, title=None):
    lib = _library(token)
    hit = next((i for i in lib if i.get("_uid") == uid), None)
    if not hit and title:
        hit = next((i for i in lib if (i.get("title") or "").strip().lower() == title.strip().lower()), None)
    return hit


def _pick_version(item, want):
    """projectVersions entry for the project's engine (exact, else newest older one)."""
    pvs = item.get("projectVersions") or []
    def vers(pv):
        return [v.replace("UE_", "") for v in pv.get("engineVersions") or []]
    exact = [pv for pv in pvs if want in vers(pv)]
    if exact:
        return exact[0], want, True
    older = sorted(((max((v for v in vers(pv) if _vkey(v) <= _vkey(want)), key=_vkey, default=None), pv) for pv in pvs), key=lambda t: _vkey(t[0]))
    older = [t for t in older if t[0]]
    if older:
        return older[-1][1], older[-1][0], False
    return (pvs[0], (vers(pvs[0]) or ["?"])[-1], False) if pvs else (None, None, False)


def _find_key(obj, key):
    if isinstance(obj, dict):
        if obj.get(key):
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r:
                return r
    return None


# ---------------------------------------------------------------- commands
def cmd_search(a):
    token = _token()
    want_type = a.type
    params = {"q": a.query, "count": str(min(max(a.n, 1), 100))}
    if a.free:
        params["is_free"] = "1"
    if want_type:
        params["listing_types"] = want_type
    if a.format:
        params["asset_formats"] = a.format
    url = "/i/listings/search?" + urllib.parse.urlencode(params)
    out, pages = [], 0
    while url and len(out) < a.n and pages < 6:
        d = _http("GET", url, token)
        pages += 1
        for r in d.get("results") or []:
            if a.free and _price(r) != "free":
                continue
            if want_type and r.get("listingType") != want_type:
                continue
            if a.format and a.format not in _formats(r):
                continue
            out.append(r)
        url = d.get("next")
    out = out[:a.n]
    ev = _engine_ver()
    if a.json:
        print(json.dumps([{"uid": r["uid"], "title": r.get("title"), "type": r.get("listingType"), "seller": _seller(r),
                           "price": _price(r), "formats": _formats(r), "ue_versions": _ue_versions(r),
                           "distribution": _ue_specs(r).get("unrealEngineDistributionMethod"),
                           "rating": (r.get("ratings") or {}).get("averageRating"), "url": _listing_url(r["uid"])} for r in out], indent=1))
        return U.OK
    if not out:
        print("no results")
        return U.OK
    for r in out:
        vs = _ue_versions(r)
        ue = (f"UE{ev}" if ev in vs else f"UE<={vs[-1]}") if vs else "-"
        rating = (r.get("ratings") or {}).get("averageRating")
        print(f"{r['uid']}  {r.get('listingType', '?'):<10} {_price(r):<9} {','.join(_formats(r)):<22} {ue:<9} "
              f"{('%.1f*' % rating) if rating else '    '}  {r.get('title', '?')} - {_seller(r)}")
    print(f"{len(out)} results (project engine {ev}; `ue fab info <uid>` for details)")
    return U.OK


def _formats_files(uid, token):
    try:
        d = _http("GET", f"/i/listings/{uid}/asset-formats", token)
    except FabError as e:
        return None, str(e)
    rows = d if isinstance(d, list) else d.get("results") or d.get("assetFormats") or []
    return rows, None


def cmd_info(a):
    token = _token()
    uid = _uid(a.listing)
    l = _http("GET", f"/i/listings/{uid}", token)
    files, ferr = _formats_files(uid, token)
    owned = None
    try:
        owned = _find_owned(token, uid, l.get("title"))
    except FabError as e:
        owned = {"_error": str(e)}
    if a.json:
        l = dict(l)
        l.pop("description", None)
        l["_files"] = files if files is not None else ferr
        l["_owned"] = None if not owned else ({k: v for k, v in owned.items() if k in ("assetId", "assetNamespace", "projectVersions", "distributionMethod", "_error")})
        print(json.dumps(l, indent=1, default=str))
        return U.OK
    ev = _engine_ver()
    print(f"{l.get('title')}  [{l.get('listingType')}]  by {_seller(l)}")
    print(f"  uid {uid}   {_listing_url(uid)}")
    cat = (l.get("category") or {}).get("name")
    rat = l.get("ratings") or {}
    print(f"  category {cat}   rating {rat.get('averageRating')} ({rat.get('total')})   published {str(l.get('publishedAt'))[:10]}"
          f"   AI-generated {l.get('isAiGenerated')}")
    for lic in l.get("licenses") or []:
        pt = lic.get("priceTier") or {}
        p = pt.get("price")
        print(f"  license {lic.get('name'):<13} {'free' if p == 0 else (str(p) + ' ' + str(pt.get('currencyCode') or ''))}{'  CC0' if lic.get('isCc0') else ''}")
    for f in l.get("assetFormats") or []:
        code = f.get("assetFormatType", {}).get("code")
        line = f"  format {code}"
        if code == "unreal-engine":
            sp = _ue_specs(l) or f.get("technicalSpecs") or {}
            vs = _ue_versions(l)
            if vs:
                line += f"  UE {vs[0]}..{vs[-1]} ({'supports' if ev in vs else 'NOT listed for'} {ev})"
            if sp.get("unrealEngineDistributionMethod"):
                line += f"  {sp['unrealEngineDistributionMethod']}"
        print(line)
    if files is None:
        print(f"  files: unavailable ({ferr})")
    else:
        for fmt in files:
            code = (fmt.get("assetFormatType") or {}).get("code") or fmt.get("code")
            for fl in fmt.get("files") or []:
                size = fl.get("fileSize") or fl.get("size")
                print(f"  file [{code}] {fl.get('uid')}  {fl.get('name') or fl.get('fileName')}"
                      + (f"  {int(size) / 1e6:.1f} MB" if isinstance(size, (int, float)) else ""))
    if owned and owned.get("_error"):
        print(f"  library: {owned['_error']}")
    elif owned:
        pv, v, exact = _pick_version(owned, ev)
        print(f"  library: OWNED ({owned.get('distributionMethod')}); engine build {v}{'' if exact else ' (no exact ' + ev + ' build)'}")
    else:
        free = any(((lic.get("priceTier") or {}).get("price") == 0) for lic in l.get("licenses") or [])
        loose = [f for f in _formats(l) if f in ("gltf", "glb", "fbx")]
        if free and loose:
            # Free listings' fbx/gltf files download without a library entry (checked on Quixel Megascans 2026-11-25);
            # only the unreal-engine format (Megaplants, packs) needs the license claimed first.
            print(f"  library: not owned - the free {'/'.join(loose)} files install as is (`ue fab add {uid} --format {loose[0]}`);"
                  f" claim it at {_listing_url(uid)} only for the unreal-engine format")
        else:
            print(f"  library: not owned - claim it at {_listing_url(uid)}")
    return U.OK


def cmd_library(a):
    token = _token()
    lib = _library(token)
    if a.grep:
        rx = re.compile(a.grep, re.I)
        lib = [i for i in lib if rx.search(i.get("title") or "") or rx.search(i.get("seller") or "")]
    if a.json:
        print(json.dumps([{"uid": i.get("_uid"), "title": i.get("title"), "seller": i.get("seller"), "type": i.get("listingType"),
                           "distribution": i.get("distributionMethod"), "assetId": i.get("assetId"),
                           "engine_versions": sorted({v.replace("UE_", "") for pv in i.get("projectVersions") or [] for v in pv.get("engineVersions") or []}, key=_vkey),
                           "url": i.get("url")} for i in lib], indent=1))
        return U.OK
    ev = _engine_ver()
    for i in lib[:a.n]:
        vs = sorted({v.replace("UE_", "") for pv in i.get("projectVersions") or [] for v in pv.get("engineVersions") or []}, key=_vkey)
        ue = (f"UE{ev}" if ev in vs else f"UE<={vs[-1]}") if vs else "-"
        print(f"{i.get('_uid') or '?':<36}  {i.get('listingType') or '?':<10} {(i.get('distributionMethod') or '').lower():<16} {ue:<9} {i.get('title')} - {i.get('seller')}")
    print(f"{min(len(lib), a.n)} of {len(lib)} owned items")
    return U.OK


def _wait_workflow(asset_id, start_size, timeout):
    log = U.LOG
    rx = re.compile(r"Fab workflow (completed|cancelled) for asset " + re.escape(asset_id))
    busy = re.compile(r"listing with Id " + re.escape(asset_id) + r" is already being processed")
    errs, t0, pos, last = [], time.time(), start_size, 0
    while time.time() - t0 < timeout:
        time.sleep(2)
        try:
            with open(log, "rb") as f:
                f.seek(pos)
                chunk = f.read()
                pos += len(chunk)
        except OSError:
            continue
        for line in chunk.decode("utf-8", "replace").splitlines():
            if "LogFab: Error" in line:
                errs.append(U.clean(line)[:300])
            if busy.search(line):
                return "busy", errs
            m = rx.search(line)
            if m:
                return m.group(1), errs
        if time.time() - last > 30:
            last = time.time()
            print(f"  ... downloading/importing ({int(time.time() - t0)}s)", flush=True)
    return "timeout", errs


def cmd_add(a):
    uid = _uid(a.listing)
    token = _token()
    if not _live_eval(_HAS_HELPER):
        raise FabError("the UECliFab editor plugin is not loaded: run `ue fab setup`, then `ue build --restart`", U.REFUSED)
    if _live_eval(_PIE_EXPR) and not a.during_pie:
        raise FabError("PIE is running (maybe the user playing): stop it first or pass --during-pie", U.REFUSED)
    l = _http("GET", f"/i/listings/{uid}", token)
    title = l.get("title") or uid
    fmts = _formats(l)
    fmt = a.format or ("unreal-engine" if "unreal-engine" in fmts else next((f for f in ("gltf", "glb", "fbx") if f in fmts), None))
    if not fmt or fmt not in fmts:
        raise FabError(f"format {fmt or '?'} not offered by '{title}' (offers: {', '.join(fmts) or 'none'})", U.REFUSED)
    owned = _find_owned(token, uid, title)
    meta = {"AssetId": uid, "AssetName": title, "AssetType": fmt, "ListingType": l.get("listingType") or "",
            "AssetNamespace": (owned or {}).get("assetNamespace") or "", "DistributionPointBaseUrls": [],
            "IsQuixel": _seller(l).lower() in ("quixel", "megascans") and fmt in ("gltf", "glb")}
    call = "add_to_project"
    if fmt == "unreal-engine":
        if not owned:
            print(f"not in your library: claim it at {_listing_url(uid)} (accept the license there), then rerun")
            return U.REFUSED
        dist = (owned.get("distributionMethod") or _ue_specs(l).get("unrealEngineDistributionMethod") or "").lower()
        if "complete_project" in dist or "project" == dist:
            raise FabError(f"'{title}' is a complete project, not addable to an existing project (create it from the Epic launcher)", U.REFUSED)
        if "plugin" in dist:
            call = "install_to_project"
        pv, ver, exact = _pick_version(owned, _engine_ver())
        if not pv or not pv.get("artifactId"):
            raise FabError(f"no downloadable engine build of '{title}' in the library entry", U.REFUSED)
        if not exact:
            print(f"warning: no {_engine_ver()} build; using the {ver} build")
        info = _http("POST", f"/e/artifacts/{pv['artifactId']}/manifest", token,
                     {"item_id": owned.get("assetId"), "namespace": owned.get("assetNamespace"), "platform": "Windows"})
        dl = (info.get("downloadInfo") or [info])[0] if isinstance(info, dict) else {}
        url = _find_key(dl, "manifestUrl") or _find_key(dl, "signedUrl") or _find_key(info, "manifestUrl")
        meta["DistributionPointBaseUrls"] = _find_key(dl, "distributionPointBaseUrls") or _find_key(info, "distributionPointBaseUrls") or []
        if not url or not meta["DistributionPointBaseUrls"]:
            raise FabError("manifest reply had no manifestUrl/distributionPointBaseUrls (keys: "
                           + ", ".join(sorted(dl.keys() if isinstance(dl, dict) else [])) + ")")
        what = f"{dist or 'asset_pack'} build {ver}"
    else:
        files, ferr = _formats_files(uid, token)
        if files is None:
            raise FabError(f"file list unavailable: {ferr}")
        cand = [fl for fmt_row in files if ((fmt_row.get("assetFormatType") or {}).get("code") or fmt_row.get("code")) == fmt
                for fl in fmt_row.get("files") or []]
        if a.file:
            cand = [fl for fl in cand if a.file.lower() in (fl.get("name") or fl.get("fileName") or "").lower() or fl.get("uid") == a.file]
        if not cand:
            raise FabError(f"no {fmt} file matches (see `ue fab info {uid}`)", U.REFUSED)
        fl = cand[0]
        try:
            d = _http("GET", f"/i/listings/{uid}/asset-formats/{fmt}/files/{fl['uid']}/download-info", token)
        except FabError as e:
            if e.code in (401, 403, 404) and not owned:
                print(f"not in your library: claim it at {_listing_url(uid)} (accept the license there), then rerun")
                return U.REFUSED
            raise
        url = _find_key(d, "downloadUrl") or _find_key(d, "url")
        if not url:
            raise FabError("download-info reply had no URL (keys: " + ", ".join(sorted(d.keys())) + ")")
        what = f"{fmt} file {fl.get('name') or fl.get('fileName')}"
    if a.dry_run:
        print(f"dry run: would {call.replace('_', ' ')} '{title}' ({what}); metadata {json.dumps({k: v for k, v in meta.items() if k != 'DistributionPointBaseUrls'})}, "
              f"{len(meta['DistributionPointBaseUrls'])} CDN base urls")
        return U.OK
    start = U.LOG.stat().st_size if U.LOG.exists() else 0
    expr = f"__import__('unreal').UECliFabLibrary.{call}({url!r}, {json.dumps(meta)!r})"
    err = _live_eval(expr, timeout=15)
    if err:
        raise FabError(f"Fab plugin refused: {err}")
    print(f"started: {title} ({what}) -> Fab plugin {call}")
    if a.no_wait:
        print(f"watch: ue log --grep \"LogFab\"   (done when 'Fab workflow completed for asset {uid}')")
        return U.OK
    state, errs = _wait_workflow(uid, start, a.timeout)
    for e in errs[-8:]:
        print("log:", e)
    if state == "completed":
        path = _live_eval(f"__import__('unreal').UECliFabLibrary.find_local_asset_path({uid!r})")
        n = _live_eval(f"len(__import__('unreal').EditorAssetLibrary.list_assets({path!r}, True, False))") if path else 0
        print(f"done: {title} -> {path or '(path not recorded; check the Content Browser)'}" + (f"  ({n} assets)" if path else ""))
        return U.OK
    if state == "busy":
        print("the Fab plugin is already processing this listing")
        return U.REFUSED
    print(f"{state}: {title}" + ("" if errs else f" (no LogFab errors; see `ue log --grep LogFab`)"))
    return U.TIMEOUT if state == "timeout" else U.SCRIPT_ERROR


def cmd_login(a):
    """The Fab plugin only tries its silent (persisted) login when a Fab tab opens, so first open one;
    --portal (or no helper plugin) starts the account-portal login in the system browser instead."""
    global _TOKEN
    if _token(required=False):
        print("already logged in")
        return U.OK
    helper = _live_eval(_HAS_HELPER)
    if helper and not a.portal:
        r = _live_eval("__import__('unreal').UECliFabLibrary.open_fab_tab()")
        how = "opened a Fab tab (silent login from the saved Epic session; sign in there if it asks)"
    else:
        r = _live_eval("(lambda u: u.UECliFabLibrary.login() if hasattr(u, 'UECliFabLibrary') else "
                       "(u.get_default_object(u.load_class(None, '/Script/Fab.FabBrowserApi')).call_method('Login') or ''))(__import__('unreal'))")
        how = "started the Epic account-portal login: finish it in the browser window"
    if r:
        raise FabError(str(r))
    print(how)
    t0 = time.time()
    while time.time() - t0 < a.timeout:
        time.sleep(3)
        _TOKEN = None
        if _token(required=False):
            print(f"logged in after {int(time.time() - t0)}s")
            return U.OK
    print("not logged in yet (rerun `ue fab status` later)")
    return U.TIMEOUT


def cmd_status(a):
    try:
        helper = _live_eval(_HAS_HELPER)
    except ConnectionError as e:
        print(f"editor: not reachable ({e})")
        return U.NO_EDITOR
    t = _token(required=False)
    c = _claims(t) if t else {}
    exp = c.get("exp")
    print(f"editor: live   UECliFab helper: {'loaded' if helper else 'MISSING (ue fab setup; ue build --restart)'}")
    print(f"fab login: {'yes' if t else 'NO (ue fab login)'}" + (f"   account {c.get('sub')}   token expires in {int((exp - time.time()) / 60)} min" if exp else ""))
    print(f"project engine: {_engine_ver()}")
    return U.OK


def cmd_setup(a):
    src = U.HERE / "plugin" / "UECliFab"
    dst = U.PROJECT.parent / "Plugins" / "UECliFab"
    if dst.exists() and not a.update:
        print(f"already installed: {dst} (--update to refresh its source)")
        return U.OK
    for f in src.rglob("*"):
        if f.is_file() and not any(p in ("Binaries", "Intermediate") for p in f.relative_to(src).parts):
            t = dst / f.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
    print(f"installed {dst}\nnext: ue build --restart   (C++ project: the plugin compiles with the editor target)")
    return U.OK


def run(a):
    try:
        return a.fab_f(a)
    except FabError as e:
        print("FAILED:", e)
        return e.code if isinstance(e.code, int) and e.code < 10 else U.SCRIPT_ERROR
    except ConnectionError as e:
        print("FAILED:", e)
        return U.NO_EDITOR


def register(sub, ue_module):
    """Add the `fab` subcommand tree to ue's argparse subparsers."""
    global U
    U = ue_module
    p = sub.add_parser("fab", help="Fab marketplace: search | info | library | add | login | status | setup")
    fs = p.add_subparsers(dest="fab_cmd", required=True)
    s = fs.add_parser("search", help="search Fab listings")
    s.add_argument("query"); s.add_argument("--free", action="store_true", help="only listings with a free license")
    s.add_argument("--type", help="listing type: 3d-model, material, vfx, animation, audio, tool-and-plugin, environment, ...")
    s.add_argument("--format", help="asset format: unreal-engine, fbx, gltf, glb, ...")
    s.add_argument("-n", type=int, default=20); s.add_argument("--json", action="store_true"); s.set_defaults(fab_f=cmd_search)
    s = fs.add_parser("info", help="details of one listing (uid or URL)")
    s.add_argument("listing"); s.add_argument("--json", action="store_true"); s.set_defaults(fab_f=cmd_info)
    s = fs.add_parser("library", help="items in your Fab library (owned/claimed)")
    s.add_argument("--grep"); s.add_argument("-n", type=int, default=200); s.add_argument("--json", action="store_true"); s.set_defaults(fab_f=cmd_library)
    s = fs.add_parser("add", help="add an owned listing to the open editor's project via the Fab plugin")
    s.add_argument("listing"); s.add_argument("--format", help="unreal-engine (default when offered) | fbx | gltf | glb")
    s.add_argument("--file", help="fbx/gltf: substring of the file name (or file uid) to pick, e.g. _mid / medium")
    s.add_argument("--dry-run", action="store_true", help="resolve ownership and the signed URL, do not install")
    s.add_argument("--no-wait", action="store_true"); s.add_argument("--timeout", type=int, default=1800)
    s.add_argument("--during-pie", action="store_true", help="allow while Play In Editor runs"); s.set_defaults(fab_f=cmd_add)
    s = fs.add_parser("login", help="log the editor's Fab plugin in (opens a Fab tab; --portal: browser login)")
    s.add_argument("--portal", action="store_true"); s.add_argument("--timeout", type=int, default=120); s.set_defaults(fab_f=cmd_login)
    s = fs.add_parser("status", help="editor link, helper plugin, Fab login, token expiry"); s.set_defaults(fab_f=cmd_status)
    s = fs.add_parser("setup", help="copy the UECliFab helper plugin into <Project>/Plugins (then ue build --restart)")
    s.add_argument("--update", action="store_true"); s.set_defaults(fab_f=cmd_setup)
    p.set_defaults(f=run)

# ue-cli

`ue` - a reliable command line for driving Unreal Engine (UE 5.8, Windows).

    python ue.py status
    python ue.py run recipes/lighting.py --env SUN=2.0
    python ue.py eval "unreal.SystemLibrary.get_engine_version()"
    python ue.py actors --cls Light
    python ue.py open --wait

Modes: `live` (open editor over Python Remote Execution), `headless`, `gpu`, `ticking` (offscreen editor with ticks), `auto`.
See `ue.py --help` and `skill/SKILL.md`. Install: `./install.sh` (shim in ~/bin, skill in ~/.claude/skills/unreal).

Config via env: `UE_ROOT`, `UE_PROJECT`, `UE_MAP`, `UE_CLI_HOME` (run folders, default ~/.ue-cli),
or `~/.ue-cli/config.json`: `{"project": "C:/path/My.uproject", "map": "/Game/Maps/X", "engine": "..."}`.
Live mode needs Project Settings > Plugins > Python > Enable Remote Execution.

## Fab (`ue fab ...`, uefab.py + plugin/UECliFab)
Search Fab, list owned items and add them to the open project through the engine Fab plugin's own
install path. Auth is the Fab plugin's EOS token, read from the open editor in eval mode (memory only,
never printed/logged/saved). Endpoints: `/i/listings/search|<uid>|<uid>/asset-formats|.../download-info`
(site API; Cloudflare challenges requests without a Bearer token), `/e/accounts/<id>/ue/library` and
`POST /e/artifacts/<artifactId>/manifest` (launcher API). `plugin/UECliFab` is a tiny editor plugin
(`ue fab setup` copies it to `<Project>/Plugins`, then build) that calls `UFabBrowserApi::AddToProject` /
`InstallToProject` by reflection, since those UFUNCTIONs are not Python-visible. Claiming items is manual.

## License
MIT, see [LICENSE](LICENSE).

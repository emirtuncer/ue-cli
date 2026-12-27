"""Offline checks, no editor needed: python tests/test_security.py"""
import argparse, io, pathlib, sys
from unittest import mock
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import ue, uefab

for url in ("/i/x?a=1", "http://evil.example/i/x?a=1"):  # the token only ever goes to fab.com, never along a redirect
    with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"{}")) as m:
        uefab._http("GET", url, "TOK")
    req = m.call_args[0][0]
    assert req.full_url == "https://www.fab.com/i/x?a=1", req.full_url
    assert "Authorization" not in req.headers and req.unredirected_hdrs["Authorization"] == "Bearer TOK"

for url in (".evil.example/x", "https:.evil.example/x", "@evil.example/x", ":pw@evil.example/x", "//evil.example/x", "https:////evil.example/x"):
    with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"{}")) as m:
        uefab._http("GET", url, "TOK")
    req = m.call_args[0][0]
    assert (req.type, req.host) == ("https", "www.fab.com"), (url, req.full_url)

args = dict(restart=False, open=None, stop_pie=False, save=False, discard=False)
with mock.patch.object(ue, "_user_editors", return_value=[]), mock.patch("subprocess.run") as run:
    run.return_value = mock.Mock(stdout="", stderr="", returncode=0)
    ue.PROJECT = pathlib.Path("C:/My Games/Game.uproject")
    assert ue.cmd_build(argparse.Namespace(target="x&calc", config="Development", **args)) == ue.REFUSED
    assert ue.cmd_build(argparse.Namespace(target=None, config="a|b", **args)) == ue.REFUSED
    assert not run.called
    assert ue.cmd_build(argparse.Namespace(target=None, config="Development", **args)) == ue.OK and run.called
    ue.PROJECT = pathlib.Path("C:/a&calc/Game.uproject")
    assert ue.cmd_build(argparse.Namespace(target=None, config="Development", **args)) == ue.REFUSED
assert (ue.SYS32 / "taskkill.exe").is_file() and (ue.SYS32 / "WindowsPowerShell/v1.0/powershell.exe").is_file()
print("ok")

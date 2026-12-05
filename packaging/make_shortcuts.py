"""Create (or re-create) the two project-root shortcuts.

The shortcuts are real ``.lnk`` files written through the Windows Script Host
``WScript.Shell`` COM object, so their absolute target / working directory /
icon paths are refreshed every time this script runs.  Re-run it after moving
the project folder::

    .venv\\Scripts\\python.exe packaging\\make_shortcuts.py
    .venv\\Scripts\\python.exe packaging\\make_shortcuts.py --verify

``--verify`` only reads the existing shortcuts back through COM and never
touches them.  Missing icons are rendered from ``web/brand.svg`` through
``make_icons.write_icons`` so both shortcuts share the same glass brand tile.
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_DIR = ROOT / "packaging" / "icons"

SHORTCUTS = (
    {
        "name": "启动视频信息提取台.lnk",
        "target": "一键启动.bat",
        "description": "启动视频信息提取台（一键启动本地服务并打开浏览器）",
        "icon": "start.ico",
    },
    {
        "name": "停止视频信息提取台.lnk",
        "target": "一键停止.bat",
        "description": "停止视频信息提取台（一键停止本地服务）",
        "icon": "stop.ico",
    },
)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_powershell(script: str) -> subprocess.CompletedProcess[str]:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _icon_path(spec: dict) -> Path:
    return ICON_DIR / spec["icon"]


def ensure_icons() -> None:
    missing = [spec["icon"] for spec in SHORTCUTS if not _icon_path(spec).is_file()]
    if not missing:
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import make_icons  # noqa: PLC0415  (deliberately local)

    make_icons.write_icons(ICON_DIR)


def create(spec: dict) -> Path:
    lnk = ROOT / spec["name"]
    icon = _icon_path(spec)
    script = "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "$ws = New-Object -ComObject WScript.Shell",
            f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk))})",
            f"$sc.TargetPath = {_ps_quote(str(ROOT / spec['target']))}",
            "$sc.Arguments = ''",
            f"$sc.WorkingDirectory = {_ps_quote(str(ROOT))}",
            f"$sc.Description = {_ps_quote(spec['description'])}",
            f"$sc.IconLocation = {_ps_quote(f'{icon},0')}",
            "$sc.WindowStyle = 1",
            "$sc.Save()",
        ]
    )
    proc = _run_powershell(script)
    if proc.returncode != 0:
        raise RuntimeError(
            f"WScript.Shell failed for {lnk.name} (rc={proc.returncode}):\n"
            f"{proc.stdout}\n{proc.stderr}"
        )
    return lnk


def read_back() -> list[dict]:
    payload = tempfile.NamedTemporaryFile(  # noqa: SIM115  (delete manually, PS needs the path)
        prefix="shortcut-check-", suffix=".json", delete=False
    )
    payload.close()
    out = Path(payload.name)
    lines = ["$ErrorActionPreference = 'Stop'", "$ws = New-Object -ComObject WScript.Shell", "$rows = @()"]
    for spec in SHORTCUTS:
        lnk = ROOT / spec["name"]
        lines += [
            f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk))})",
            "$rows += [ordered]@{",
            f"  shortcut = {_ps_quote(str(lnk))}",
            "  exists = (Test-Path -LiteralPath " + _ps_quote(str(lnk)) + ")",
            "  target = $sc.TargetPath",
            "  arguments = $sc.Arguments",
            "  workingDirectory = $sc.WorkingDirectory",
            "  iconLocation = $sc.IconLocation",
            "  description = $sc.Description",
            "  targetExists = [bool]($sc.TargetPath -and (Test-Path -LiteralPath $sc.TargetPath))",
            "}",
        ]
    lines += [
        "$json = ConvertTo-Json -InputObject @($rows) -Compress",
        f"[IO.File]::WriteAllText({_ps_quote(str(out))}, $json, (New-Object Text.UTF8Encoding($false)))",
    ]
    try:
        proc = _run_powershell("\n".join(lines))
        if proc.returncode != 0:
            raise RuntimeError(f"COM read-back failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
        return json.loads(out.read_text(encoding="utf-8-sig"))
    finally:
        out.unlink(missing_ok=True)


def _print_rows(rows: list[dict]) -> None:
    for row in rows:
        print(f"shortcut        : {row['shortcut']}  [{'exists' if row['exists'] else 'MISSING'}]")
        print(f"  target        : {row['target']}  [{'exists' if row['targetExists'] else 'MISSING'}]")
        print(f"  arguments     : {row['arguments']!r}")
        print(f"  working dir   : {row['workingDirectory']}")
        print(f"  icon location : {row['iconLocation']}")
        print(f"  description   : {row['description']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="only read the existing shortcuts back through COM")
    args = parser.parse_args(argv)

    if not args.verify:
        ensure_icons()
        for spec in SHORTCUTS:
            lnk = create(spec)
            target = ROOT / spec["target"]
            note = "" if target.is_file() else "  (target not created yet)"
            print(f"created: {lnk}{note}")

    rows = read_back()
    _print_rows(rows)

    ok = all(row["exists"] and row["target"] for row in rows)
    for row in rows:
        if not row["targetExists"]:
            print(f"warning: target missing on disk: {row['target']}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

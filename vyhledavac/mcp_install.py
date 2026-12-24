"""Připojení vyhledávače ke Claudovi jedním příkazem.

``python -m vyhledavac.mcp --install`` (na Windows dvojklik na ``Pripojit-Claude.bat``):

* **Claude Desktop** – doplní server do ``claude_desktop_config.json``; ostatní
  nastavení zůstane a původní soubor se uloží vedle jako ``.zaloha``;
* **Claude Code** – když je nainstalovaný příkaz ``claude``, přidá server pro
  celý účet (``--scope user``), takže funguje v každé složce.

Server se spouští s ``PYTHONPATH`` na složku programu: Claude Desktop pracovní
složku (``cwd``) z nastavení spolehlivě nepoužívá a ``claude mcp add`` ji neumí.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

NAME = "vyhledavac-spoju"


def python_bin() -> str:
    # Bez .resolve() – na Linuxu/macOS je .venv/bin/python symlink na systémový
    # Python a jeho rozbalením by se ztratilo virtuální prostředí.
    path = os.path.abspath(sys.executable)
    return path[:-len("pythonw.exe")] + "python.exe" if path.lower().endswith("pythonw.exe") else path


def server_entry() -> dict[str, Any]:
    root = str(Path(__file__).resolve().parent.parent)
    return {"command": python_bin(), "args": ["-m", "vyhledavac.mcp"],
            "env": {"PYTHONPATH": root, "PYTHONUTF8": "1"}}


def claude_code_args() -> list[str]:
    entry = server_entry()
    env = [part for key, value in entry["env"].items() for part in ("-e", f"{key}={value}")]
    return ["mcp", "add", "--scope", "user", NAME, *env, "--", entry["command"], *entry["args"]]


def desktop_dirs() -> list[Path]:
    """Složky s nastavením Claude Desktop, které na tomhle počítači jsou."""
    home = Path.home()
    if sys.platform == "win32":
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        # aplikace z Microsoft Store / MSIX má vlastní přesměrovanou složku
        found = [roaming / "Claude", *local.glob("Packages/Claude_*/LocalCache/Roaming/Claude")]
    elif sys.platform == "darwin":
        found = [home / "Library/Application Support/Claude"]
    else:
        found = [Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Claude"]
    return [path for path in found if path.is_dir()]


def install_desktop(folder: Path) -> Path:
    """Doplní server do nastavení. Nečitelný soubor nepřepíše (``ValueError``)."""
    path = folder / "claude_desktop_config.json"
    config: Any = {}
    if path.exists():
        text = path.read_text(encoding="utf-8-sig")
        if text.strip():
            try:
                config = json.loads(text)
            except ValueError as exc:
                raise ValueError(f"{path} není platný JSON ({exc}) – nechávám ho beze změny") from exc
        if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
            raise ValueError(f"{path} má nečekaný obsah – nechávám ho beze změny")
        if config.get("mcpServers", {}).get(NAME) == server_entry():
            return path
        shutil.copy2(path, path.with_name(path.name + ".zaloha"))
    config.setdefault("mcpServers", {})[NAME] = server_entry()
    fresh = path.with_name(path.name + ".tmp")
    fresh.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(fresh, path)
    return path


def install_code() -> bool | None:
    """Přidá server do Claude Code; ``None`` = příkaz ``claude`` tu není."""
    claude = shutil.which("claude")
    if claude is None:
        return None
    options: dict[str, Any] = {"capture_output": True, "text": True, "encoding": "utf-8",
                               "errors": "replace", "timeout": 60}
    try:
        subprocess.run([claude, "mcp", "remove", "--scope", "user", NAME], **options)
        done = subprocess.run([claude, *claude_code_args()], **options)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"  Claude Code: {exc}")
        return False
    if done.returncode:
        print(f"  Claude Code: {(done.stderr or done.stdout).strip()[:300]}")
    return done.returncode == 0


def install() -> int:
    connected = failed = False
    for folder in desktop_dirs():
        try:
            path = install_desktop(folder)
        except (OSError, ValueError) as exc:
            failed = True
            print(f"  Claude Desktop: {exc}")
        else:
            connected = True
            print(f"  Claude Desktop: připojeno ({path})")
            print("    Claude teď úplně ukončete (i u hodin vpravo dole) a znovu spusťte.")
    code = install_code()
    if code:
        connected = True
        print("  Claude Code: připojeno pro všechny složky")
    failed = failed or code is False
    if not connected and not failed:
        print("  Claude Desktop ani Claude Code tu nevidím.")
        print("  Nainstalujte Claude Desktop z https://claude.ai/download, jednou ho spusťte a zkuste to znovu.")
    if connected:
        print("\n  Pak se Clauda zeptejte třeba: Najdi mi nejlevnější spojení z Prahy do Vídně zítra ráno.")
    return 0 if connected and not failed else 1

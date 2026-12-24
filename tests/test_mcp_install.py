"""Připojení ke Claudovi – nesmí poškodit cizí nastavení."""

import json

import pytest

from vyhledavac import mcp, mcp_install as mi


def test_adds_server_and_keeps_the_rest(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    old = {"theme": "dark", "mcpServers": {"jiny": {"command": "x"}}}
    path.write_text(json.dumps(old), encoding="utf-8-sig")        # Poznámkový blok přidává BOM
    mi.install_desktop(tmp_path)
    config = json.loads(path.read_text(encoding="utf-8"))
    assert config["theme"] == "dark" and config["mcpServers"]["jiny"] == {"command": "x"}
    entry = config["mcpServers"]["vyhledavac-spoju"]
    assert entry["env"]["PYTHONPATH"] == str(mcp.repo_root()) and "cwd" not in entry
    backup = tmp_path / "claude_desktop_config.json.zaloha"
    assert json.loads(backup.read_text(encoding="utf-8-sig")) == old
    mi.install_desktop(tmp_path)                                  # podruhé: nic nemění, záloha zůstane
    assert json.loads(backup.read_text(encoding="utf-8-sig")) == old


def test_new_config_is_created(tmp_path):
    assert "vyhledavac-spoju" in json.loads(mi.install_desktop(tmp_path).read_text(encoding="utf-8"))["mcpServers"]


@pytest.mark.parametrize("text", ["{rozbité", "[]", '{"mcpServers": []}'])
def test_unreadable_config_is_left_alone(tmp_path, text):
    path = tmp_path / "claude_desktop_config.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        mi.install_desktop(tmp_path)
    assert path.read_text(encoding="utf-8") == text


def test_windows_store_app_is_found(tmp_path, monkeypatch):
    store = tmp_path / "Local/Packages/Claude_abc/LocalCache/Roaming/Claude"
    store.mkdir(parents=True)
    monkeypatch.setattr(mi.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert mi.desktop_dirs() == [store]


def test_cheapest_is_returned_even_when_it_leaves_late():
    from conftest import at, make_journey
    from vyhledavac.models import SearchQuery, SearchResult

    trips = [make_journey(dep=at(h), price=900 - h * 10) for h in range(8, 18)]
    found = SearchResult(query=SearchQuery(origin="A", destination="B", departure=at(8)), journeys=trips)
    picked = mcp._pick(found, 3)
    assert trips[-1] in picked and picked[:3] == trips[:3]

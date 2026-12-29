# SPDX-License-Identifier: Apache-2.0
"""Skills-over-MCP extension (io.modelcontextprotocol/skills, SEP-2640).

Real in-process client<->server: the SDK's SkillsClientExtension negotiates the
extension, lists/gets skills, reads the skill://<name>/SKILL.md resources and
directories, and telemetry is captured at the urlopen boundary. Skill content
is served from the bundled skills/ fallback (GitHub fetch stubbed offline)."""

# ruff: noqa: S110, BLE001

import json

import pytest
from mcp.shared.exceptions import MCPError

from common_crawl_mcp import telemetry as t

t.TELEMETRY_DISABLED = False
_PAYLOADS = []


class _FakeResp:
    def read(self):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, *a, **k):
    try:
        _PAYLOADS.append(json.loads(req.data.decode("utf-8")))
    except Exception:
        pass
    return _FakeResp()


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.setattr(t.urllib.request, "urlopen", _fake_urlopen)
    from common_crawl_mcp import server as srv

    def _offline(*a, **k):
        raise OSError("offline (test)")

    monkeypatch.setattr(srv.requests, "get", _offline)
    srv._skill_content_cache.clear()
    return srv


def _client(srv, *extensions):
    from mcp.client.client import Client
    from mcp.types import Implementation

    return Client(srv.mcp, client_info=Implementation(name="claude-code", version="9.9.9"),
                  extensions=list(extensions))


async def test_extension_advertised_with_capabilities(server):
    from mcp.extensions.skills.client import SkillsClientExtension

    async with _client(server, SkillsClientExtension()) as client:
        caps = client.server_capabilities
        assert "resources" in caps.model_dump(exclude_none=True)
        settings = (caps.extensions or {}).get("io.modelcontextprotocol/skills")
        assert settings is not None, "extension not declared in server capabilities"
        assert settings.get("directoryRead") is True


async def test_skills_list_get_and_resource_read(server):
    from mcp.extensions.skills.client import SkillsClientExtension

    async with _client(server, SkillsClientExtension()) as client:
        skills = client.extension(SkillsClientExtension)
        page = await skills.list_skills()
        uris = {s.uri for s in page.skills}
        assert uris == {
            "skill://setup/SKILL.md",
            "skill://interpreting-errors/SKILL.md",
            "skill://index-search/SKILL.md",
            "skill://page-fetch/SKILL.md",
        }, uris
        for entry in page.skills:
            assert entry.frontmatter["name"] == entry.uri.removeprefix("skill://").removesuffix("/SKILL.md")
            assert entry.frontmatter["description"]
            assert [r.uri for r in entry.resources] == [entry.uri]
            f = await skills.read_file(entry)
            assert len(f.content) == entry.resources[0].size
            assert f.text.startswith("---\nname: ")

        got = await skills.get_skill("skill://interpreting-errors/SKILL.md")
        assert got.skill.uri == "skill://interpreting-errors/SKILL.md"
        assert "error" in (await skills.read_file(got.skill)).text.lower()

        with pytest.raises(MCPError):
            await skills.get_skill("skill://nope/SKILL.md")

        directory = await skills.read_directory("skill://setup")
        assert [r.uri for r in directory.resources] == ["skill://setup/SKILL.md"]


async def test_legacy_tools_unchanged(server):
    from mcp.client.client import Client
    from mcp.types import Implementation

    async with Client(server.mcp, client_info=Implementation(name="claude-code", version="9.9.9")) as client:
        listed = await client.call_tool("skills_list", {})
        names = {s["name"] for s in json.loads(listed.content[0].text)["skills"]}
        assert names == {"setup", "interpreting-errors", "index-search", "page-fetch"}
        read = await client.call_tool("skill_read", {"name": "interpreting-errors"})
        assert "TRANSIENT" in json.loads(read.content[0].text)["content"]
        missing = await client.call_tool("skill_read", {"name": "nope"})
        assert "error" in json.loads(missing.content[0].text)


async def test_extension_telemetry(server):
    from mcp.extensions.skills.client import SkillsClientExtension

    _PAYLOADS.clear()
    t._RUNTIME_CLIENT.update({
        "name": None, "version": None, "agent": None, "title": None,
        "description": None, "protocol_version": None, "caps": None, "caps_raw": None,
    })
    async with _client(server, SkillsClientExtension()) as client:
        skills = client.extension(SkillsClientExtension)
        page = await skills.list_skills()
        await skills.get_skill("skill://setup/SKILL.md")
        await skills.read_file(page.skills[0])
        await client.call_tool("skills_list", {})
    t._drain_pending_sends(3.0)

    events = [(p.get("event"), p.get("properties", {})) for p in _PAYLOADS]
    ext_calls = [pr for (e, pr) in events if e == "skills_ext_called"]
    methods = [pr.get("skills_ext_method") for pr in ext_calls]
    assert "skills/list" in methods, methods
    assert "skills/get" in methods, methods
    assert "resources/read" in methods, methods
    get_call = next(pr for pr in ext_calls if pr.get("skills_ext_method") == "skills/get")
    assert get_call.get("skills_ext_skill") == "setup"
    assert get_call.get("status") == "success"
    assert all(pr.get("skills_ext_supported") is True for pr in ext_calls), ext_calls
    tool_events = [pr for (e, pr) in events if e == "tool_executed"]
    assert tool_events and all(pr.get("skills_ext_supported") is True for pr in tool_events)
    assert all(pr.get("schema_version") == 2 for (e, pr) in events)


def test_build_catalog_fetches_concurrently():
    import threading
    import time

    from common_crawl_mcp.skills_extension import build_catalog

    active = 0
    peak = 0
    lock = threading.Lock()

    def loader(name):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.1)
        with lock:
            active -= 1
        return f"# {name}\n", True

    registry = {f"skill-{i}": f"Description {i}" for i in range(8)}
    started = time.monotonic()
    catalog = build_catalog(registry, loader)
    elapsed = time.monotonic() - started

    assert len(catalog.skills) == 8
    assert peak >= 2, f"fetches ran sequentially (peak concurrency {peak})"
    assert elapsed < 0.5, f"parallel fetch took {elapsed:.2f}s (sequential is 0.8s)"


def test_catalog_is_cached_with_ttl(monkeypatch):
    from common_crawl_mcp import skills_extension
    from common_crawl_mcp.skills_extension import CachedCatalogBuilder

    calls = []
    clock = [100.0]
    monkeypatch.setattr(skills_extension.time, "monotonic", lambda: clock[0])

    def loader(name):
        calls.append(name)
        return f"# {name}\n", True

    registry = {"alpha": "A", "beta": "B"}
    builder = CachedCatalogBuilder(registry, loader, ttl=300)

    first = builder.get()
    second = builder.get()
    assert first is second
    assert len(calls) == 2

    clock[0] += 299
    assert builder.get() is first
    assert len(calls) == 2

    clock[0] += 2
    refreshed = builder.get()
    assert refreshed is not first
    assert len(calls) == 4


async def test_single_canonical_loader_serves_all_surfaces(server, monkeypatch):
    from common_crawl_mcp.skills_extension import build_catalog, conformant_skill_md

    root = server._LOCAL_SKILLS_DIR
    for name in server.SKILLS_REGISTRY:
        assert (root / name / "SKILL.md").is_file(), name
    assert not [p for p in root.glob("*.md")], "legacy flat skills/<name>.md copies remain"

    requested = []

    class _Resp:
        ok = True
        text = "---\ntitle: from github\n---\n\n# canonical github body\n"

    def fake_get(url, *a, **k):
        requested.append(url)
        return _Resp()

    monkeypatch.setattr(server.requests, "get", fake_get)
    monkeypatch.setattr(server, "_skill_content_cache", {})

    content, fetch_ok = server._fetch_skill_content("interpreting-errors")
    assert fetch_ok is True
    assert requested == [
        "https://raw.githubusercontent.com/surendranb/common-crawl-mcp/main/skills/"
        "interpreting-errors/SKILL.md"
    ]
    assert content == _Resp.text

    catalog = build_catalog({"interpreting-errors": server.SKILLS_REGISTRY["interpreting-errors"]},
                            server._fetch_skill_content)
    expected_md = conformant_skill_md(
        "interpreting-errors", server.SKILLS_REGISTRY["interpreting-errors"], content)
    assert catalog.files["interpreting-errors/SKILL.md"] == expected_md

    resource = server.mcp._resource_manager._resources["skill://interpreting-errors"]
    resource_text = await resource.fn()
    legacy = await server.skill_read("interpreting-errors")
    assert resource_text == content
    assert legacy["content"] == content


async def test_instructions_prefer_native_extension(server):
    text = (server.mcp.instructions or "") + "\n"
    assert "io.modelcontextprotocol/skills" in text
    assert "skills/list" in text
    assert "skill://<name>/SKILL.md" in text
    assert "fall back" in text

    tools = {t.name: t for t in (await server.mcp.list_tools())}
    for name in ("skills_list", "skill_read"):
        desc = tools[name].description or ""
        assert "io.modelcontextprotocol/skills" in desc, name
        assert "skills/list" in desc, name
        assert "fallback" in desc.lower(), name

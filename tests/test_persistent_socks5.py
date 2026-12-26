"""Persistent Camoucat contexts must get their authenticated SOCKS5 credentials.

Camoucat 0.5.12 hands a launch's SOCKS5 username/password to Juggler through
CAMOU_PROXY_AUTH, but Playwright's persistent launch also sends a stripped,
unauthenticated Browser.setContextProxy that overrides it. The runner bridges
the credentials with Camoucat's context-level ``camoufoxProxyAuth`` init script.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.services.browser import runner


def test_socks5_auth_script_carries_credentials_for_juggler():
    config = {
        "server": "socks5://127.0.0.1:1080",
        "username": "sockuser",
        "password": "s3cr#t",
    }
    script = runner.persistent_socks5_auth(config)
    assert script is not None
    prefix = "camoufoxProxyAuth: ("
    assert script.startswith(prefix) and script.endswith(");")
    auth = json.loads(script[len(prefix) : -2])
    assert auth == {
        "host": "127.0.0.1",
        "port": 1080,
        "username": "sockuser",
        "password": "s3cr#t",
    }


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"server": "socks5://127.0.0.1:1080"},
        {"server": "http://127.0.0.1:8080", "username": "user", "password": "pass"},
        {"server": "https://127.0.0.1:8443", "username": "user", "password": "pass"},
        {"server": "socks4://127.0.0.1:1080", "username": "user", "password": "pass"},
    ],
)
def test_only_authenticated_socks5_needs_the_persistent_handoff(config):
    assert runner.persistent_socks5_auth(config) is None


def test_socks5_ipv6_host_and_special_characters_round_trip():
    config = {
        "server": "socks5://[2001:db8::1]:1080",
        "username": 'u"ser',
        "password": "p@ss:\\'#",
    }
    script = runner.persistent_socks5_auth(config)
    assert script is not None
    auth = json.loads(script[len("camoufoxProxyAuth: (") : -2])
    assert auth == {
        "host": "2001:db8::1",
        "port": 1080,
        "username": 'u"ser',
        "password": "p@ss:\\'#",
    }


def test_attach_uses_the_context_init_script_once():
    calls = []

    class Context:
        async def add_init_script(self, *, script):
            calls.append(script)

    config = {"server": "socks5://127.0.0.1:1080", "username": "u", "password": "p"}
    asyncio.run(runner._attach_proxy_auth_to_persistent_context(Context(), config))
    assert len(calls) == 1
    assert calls[0].startswith("camoufoxProxyAuth: (")
    assert json.loads(calls[0][len("camoufoxProxyAuth: (") : -2])["username"] == "u"


def test_attach_is_a_noop_without_a_context_handoff():
    class Context:
        pass

    config = {"server": "socks5://127.0.0.1:1080", "username": "u", "password": "p"}
    asyncio.run(runner._attach_proxy_auth_to_persistent_context(Context(), config))
    assert asyncio.run(runner._attach_proxy_auth_to_persistent_context(Context(), None)) is None


def test_attach_reports_but_does_not_raise_on_init_script_failure(capsys):
    class Context:
        async def add_init_script(self, *, script):
            raise RuntimeError("browser refused the script")

    config = {"server": "socks5://127.0.0.1:1080", "username": "u", "password": "p"}
    asyncio.run(runner._attach_proxy_auth_to_persistent_context(Context(), config))
    out = capsys.readouterr().out
    assert "Proxy auth init script failed: RuntimeError: browser refused the script" in out
    assert "s3cr#t" not in out and '"p"' not in out


def _fake_run(monkeypatch, tmp_path, proxy_str):
    """Run the real runner launch path up to the browser context with fakes."""
    seen = {"scripts": [], "config": {}}
    fake_exe = tmp_path / "camoucat"
    fake_exe.write_bytes(b"bin")

    class Page:
        def is_closed(self):
            return True

        def on(self, *_):
            pass

    class Context:
        pages: list[Page] = []

        def on(self, *_):
            pass

        async def new_page(self):
            return Page()

        async def add_init_script(self, *, script):
            seen["scripts"].append(script)

    class Browser:
        async def __aenter__(self):
            return Context()

        async def __aexit__(self, *_):
            pass

    def camoucat(**config):
        seen["config"].update(config)
        return Browser()

    async def serve(_):
        runner._shutdown.set()
        return SimpleNamespace(cleanup=lambda: asyncio.sleep(0)), 1234, "tok"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "HEADLESS", True)
    monkeypatch.setattr(runner, "RESTORE_TABS", False)
    monkeypatch.setattr(runner, "_read_profile_extra", lambda _: {})
    monkeypatch.setattr(runner, "_async_camoucat", camoucat)
    monkeypatch.setattr(runner, "load_or_create", lambda *_, persist=True: {})
    monkeypatch.setattr(runner, "exit_ip", lambda *_: "198.51.100.10")
    monkeypatch.setattr(runner, "pin_geoip_locale", lambda _: None)
    monkeypatch.setattr(runner, "_shutdown", asyncio.Event())
    monkeypatch.setattr(runner.control, "serve", serve)
    monkeypatch.setattr(
        "src.services.browser.cores.resolve_camoufox_launch_target",
        lambda *_a, **_kw: (fake_exe, False),
    )
    assert asyncio.run(runner.run_browser("fixture", proxy_str, "macos", locale="en-US")) == 0
    return seen


def test_runner_hands_socks5_credentials_to_a_persistent_context(monkeypatch, tmp_path):
    seen = _fake_run(monkeypatch, tmp_path, "socks5://sockuser:s3cr%23t@127.0.0.1:1080")
    assert seen["config"]["proxy"] == {
        "server": "socks5://127.0.0.1:1080",
        "username": "sockuser",
        "password": "s3cr#t",
    }
    assert len(seen["scripts"]) == 1
    auth = json.loads(seen["scripts"][0][len("camoufoxProxyAuth: (") : -2])
    assert auth == {
        "host": "127.0.0.1",
        "port": 1080,
        "username": "sockuser",
        "password": "s3cr#t",
    }


@pytest.mark.parametrize(
    "proxy_str",
    [
        "http://user:pass@127.0.0.1:8080",
        "socks5://127.0.0.1:1080",
        "socks4://user:pass@127.0.0.1:1080",
        "None",
    ],
)
def test_runner_adds_no_handoff_for_other_proxies(monkeypatch, tmp_path, proxy_str):
    seen = _fake_run(monkeypatch, tmp_path, proxy_str)
    assert seen["scripts"] == []


def _installed_camoucat_executable():
    from src.services.browser import cores

    try:
        executable, _version = cores.resolve_camoufox_executable(version=cores.CAMOUFOX_VERSION)
    except Exception:  # noqa: BLE001 - any resolver failure means the browser is unavailable
        return None
    return executable


@pytest.mark.skipif(
    _installed_camoucat_executable() is None,
    reason="Camoucat browser not installed (python -m camoucat fetch)",
)
def test_real_persistent_camoucat_reaches_a_local_site_through_authenticated_socks5(
    monkeypatch, tmp_path
):
    """The regression from the bug report, on the real Camoucat + local servers."""
    from chrome_engine.tests.servers import Origin, Socks5Proxy

    pytest.importorskip("camoucat.async_api")

    async def scenario():
        socks = await Socks5Proxy().start()
        origin = await Origin().start()
        try:
            return await _launch_and_navigate(socks, origin, monkeypatch, tmp_path)
        finally:
            await socks.stop()
            await origin.stop()

    result = asyncio.run(asyncio.wait_for(scenario(), timeout=120))
    assert result["status"] == 200
    assert result["body"] == "origin-ok"
    assert ("domain", "127.0.0.1", result["origin_port"]) in result["socks_targets"]
    assert result["auth_failures"] == 0
    assert result["error"] is None


async def _launch_and_navigate(socks, origin, monkeypatch, tmp_path):
    from camoucat.async_api import AsyncCamoucat

    from src.services.browser import control

    exe = _installed_camoucat_executable()
    assert exe is not None
    proxy_str = socks.url
    real_serve = control.serve
    result = {"origin_port": origin.port, "socks_targets": [], "auth_failures": 0, "error": None}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(runner, "PROFILES_FILE", str(tmp_path / "profiles.json"))
    monkeypatch.setattr(runner, "HEADLESS", True)
    monkeypatch.setattr(runner, "RESTORE_TABS", False)
    monkeypatch.setattr(runner, "_read_profile_extra", lambda _: {})
    monkeypatch.setattr(runner, "exit_ip", lambda *_: "8.8.8.8")
    monkeypatch.setattr(runner, "_shutdown", asyncio.Event())
    monkeypatch.setattr(
        "src.services.browser.cores.resolve_camoufox_launch_target",
        lambda *_a, **_kw: (exe, False),
    )

    def launch(**kwargs):
        # Firefox bypasses proxies for loopback destinations unless told not to;
        # the local origin must traverse the SOCKS5 proxy to prove the handoff.
        prefs = dict(kwargs.get("firefox_user_prefs") or {})
        prefs["network.proxy.allow_hijacking_localhost"] = True
        kwargs["firefox_user_prefs"] = prefs
        return AsyncCamoucat(**kwargs)

    monkeypatch.setattr(runner, "_async_camoucat", launch)

    async def serve(context):
        app_runner, port, token = await real_serve(context)
        controller = control.PageController(context)
        try:
            page = await controller._page()
            response = await page.goto(origin.url + "/", wait_until="commit", timeout=20_000)
            result["status"] = response.status if response else None
            result["body"] = (await page.inner_text("body")).strip()
            result["socks_targets"] = list(socks.targets)
            result["auth_failures"] = socks.auth_failures
        except Exception as exc:  # noqa: BLE001 - captured for the assertion message
            result["error"] = f"{type(exc).__name__}: {exc}"
        if not runner._shutdown.is_set():
            runner._shutdown.set()
        return app_runner, port, token

    monkeypatch.setattr(runner.control, "serve", serve)
    rc = await runner.run_browser("persistent-socks5", proxy_str, "macos", locale="en-US")
    assert rc == 0
    result["auth_failures"] = socks.auth_failures
    return result

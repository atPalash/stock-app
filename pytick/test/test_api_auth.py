"""Authentication-at-the-proxy tests (Caddy entrypoint, ADR superseded).

Auth moved from the apps to Caddy (``Caddyfile``): it is the only
published port, it requires a per-route ``X-API-Key`` for ``/ind/*``,
``/us/*`` and ``/dev/*``, strips the prefix and drops the key before
proxying. Apps publish no host ports and do no auth of their own.

Seams under test:

1. HTTP seam -- ``main.app`` through ``TestClient``: routes answer
   without any key (internal/container-network callers only; the
   public path is gated by Caddy, covered by seam 3).
2. ``request_server()`` seam -- no API key is sent on direct
   container-localhost calls.
3. Config seam -- ``Caddyfile`` routes/matchers and
   ``docker-compose.yml`` (caddy service, unpublished app ports,
   required per-route keys) plus ``.env_example``, parsed as data.
"""
import asyncio
import importlib
import logging
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Exactly 32 chars: the shortest accepted key (spec: <32 is unconfigured,
# documented generation is 64 hex chars from `openssl rand -hex 32`).
VALID_KEY = "0123456789abcdef0123456789abcdef"
WRONG_KEY = "f" * 64
SHORT_KEY = "x" * 31


# --------------------------------------------------------------------------
# Stubs for main.py's imports. pytick internals are always stubbed so the
# import is deterministic (no redis/config/Discord side effects); external
# packages are stubbed only when not installed.
# --------------------------------------------------------------------------

class _StubModule(types.ModuleType):
    def __getattr__(self, name):
        return lambda *a, **k: None


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__path__ = []
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


class FakeDF:
    def replace(self, mapping):
        return self

    def to_dict(self, orient="records"):
        return [{"close": 1.0}]


class FakeImage:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeDataFrameHandler:
    def __init__(self, *a, **k):
        pass

    def get_tables(self, tickers=None, interval=None):
        ticker = (tickers or ["TCS"])[0]
        return {"success": True, "data": {ticker: FakeDF()}}

    def set_tables(self, *a, **k):
        pass

    def add_tables(self, *a, **k):
        pass


class FakeNotificationHandler:
    def __init__(self, *a, **k):
        pass

    def get_corporate_actions(self, tickers=None):
        ticker = (tickers or ["TCS"])[0]
        return {"success": True, "data": {ticker: FakeDF()}}

    def set_corporate_actions(self, *a, **k):
        pass


class FakeQueryHandler:
    def __init__(self, *a, **k):
        pass

    def get_gherkin_result(self, gherkin_str=None):
        return True, [{"ticker": "TCS"}], [], FakeDF()


async def fake_comparator_run(disconnected=None, query_handler=None, **kwargs):
    return {"image": FakeImage(), "data": [{"ticker": "TCS"}]}


class _Noop:
    def __init__(self, *a, **k):
        pass

    def __call__(self, *a, **k):
        return None

    def start(self, *a, **k):
        pass

    def stop(self, *a, **k):
        pass

    def add_periodic_job(self, *a, **k):
        pass


def _external_stub(name, **attrs):
    mod = _StubModule(name)
    mod.__dict__.update(attrs)
    return mod


def _missing_module(name, stub):
    try:
        importlib.import_module(name)
        return None
    except Exception:
        return stub


@contextmanager
def stubbed_main_import(tmp_path):
    """Install stub modules, yield, then restore sys.modules."""
    instruments = tmp_path / "instruments.csv"
    instruments.write_text("instrument_token,tradingsymbol\n1,TCS\n")
    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)

    fake_config = {
        "tz": "Asia/Kolkata",
        "indices": {},
        "indicators": {},
        "cron_schedules": {},
        "cron_notification": {},
        "interval_limits": {},
        "interval_translation": {},
        "interval_seconds": {},
        "app_data_path": str(appdata),
        "zerodha_instrument_tokens_path": str(instruments),
        "discord_llm_msg": "",
        "trading_view_url": "",
        "google_finance_url": "https://www.google.com/finance/quote/{t}:NSE",
        "zerodha_url": "",
        "link_type": "zerodha",
        "backtest_iterations": 1,
    }

    query_pkg = _module("pytick.query")
    query_sub = _module("pytick.query.query", QueryHandler=FakeQueryHandler)
    query_pkg.query = query_sub
    query_pkg.QueryHandler = FakeQueryHandler
    comparator_mod = _module("pytick.query.comparator", run=fake_comparator_run)
    query_pkg.comparator = comparator_mod

    fake_utility = _module(
        "pytick.utility.utility",
        get_app_config=lambda: (dict(fake_config), ["TCS"]),
        get_logger=lambda name, level=logging.INFO: logging.getLogger(name),
        read_config=lambda file_path: {},
        read_file=lambda file_path: "",
        get_discord_token=lambda: "",
    )

    modules = {
        "pytick": _module("pytick"),
        "pytick.bot": _module("pytick.bot"),
        "pytick.bot.discordbot": _module(
            "pytick.bot.discordbot", BotConfig=_Noop, DiscordBot=_Noop),
        "pytick.llm": _module("pytick.llm"),
        "pytick.llm.prompt": _module(
            "pytick.llm.prompt", generate_prompt=lambda **k: None),
        "pytick.query": query_pkg,
        "pytick.query.query": query_sub,
        "pytick.query.comparator": comparator_mod,
        "pytick.scheduler": _module("pytick.scheduler"),
        "pytick.scheduler.event_handler": _module(
            "pytick.scheduler.event_handler", EventHandler=_Noop),
        "pytick.scheduler.scheduler": _module(
            "pytick.scheduler.scheduler", Scheduler=_Noop),
        "pytick.utility": _module("pytick.utility"),
        "pytick.utility.convo_store": _module(
            "pytick.utility.convo_store", ConvoStore=_Noop),
        "pytick.utility.utility": fake_utility,
        "pytick.dataframe": _module("pytick.dataframe"),
        "pytick.dataframe.dataframe": _module(
            "pytick.dataframe.dataframe", DataFrameHandler=FakeDataFrameHandler),
        "pytick.dataframe.notification": _module(
            "pytick.dataframe.notification",
            NotificationHandler=FakeNotificationHandler),
    }
    for name, stub in {
        "numpy": _external_stub("numpy", nan=float("nan")),
        "pandas": _external_stub(
            "pandas", read_csv=lambda *a, **k: object()),
        "redis": _external_stub("redis", from_url=lambda *a, **k: object()),
        "func_timeout": _external_stub(
            "func_timeout",
            func_timeout=lambda *a, **k: None,
            FunctionTimedOut=type("FunctionTimedOut", (Exception,), {})),
        "uvicorn": _external_stub("uvicorn", run=lambda *a, **k: None),
    }.items():
        missing = _missing_module(name, stub)
        if missing is not None:
            modules[name] = missing

    saved = {name: sys.modules.get(name) for name in modules}
    # A host .env must not leak APP_API_KEY into the unset-key cases.
    dotenv_mod = sys.modules.get("dotenv")
    saved_load = getattr(dotenv_mod, "load_dotenv", None) if dotenv_mod else None
    if dotenv_mod is not None and saved_load is not None:
        dotenv_mod.load_dotenv = lambda *a, **k: False
    sys.modules.update(modules)
    try:
        yield
    finally:
        if dotenv_mod is not None and saved_load is not None:
            dotenv_mod.load_dotenv = saved_load
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


@pytest.fixture()
def api_client_factory(monkeypatch, tmp_path):
    """Return a factory: call with the server APP_API_KEY (or None for
    unset) to get a TestClient for a freshly loaded main.app."""

    def load(env_value):
        if env_value is None:
            monkeypatch.delenv("APP_API_KEY", raising=False)
        else:
            monkeypatch.setenv("APP_API_KEY", env_value)
        with stubbed_main_import(tmp_path):
            if "main" in sys.modules:
                main_mod = importlib.reload(sys.modules["main"])
            else:
                main_mod = importlib.import_module("main")
        return TestClient(main_mod.app)

    return load


# Route table: (method, path, json body or None)
ROUTES = [
    ("GET", "/", None),
    ("GET", "/health", None),
    ("GET", "/df/TCS/day", None),
    ("GET", "/notification/TCS", None),
    ("POST", "/gherkin",
     {"gherkin": "Feature: t\nScenario: s\nGiven stocks from list TCS\n"
                 "When let close = latest in 1 samples of day close\n"
                 "Then list bull = tickers with close > 0"}),
    ("POST", "/compare", {"queries": []}),
]


def call(client, route, headers=None):
    method, path, body = route
    return client.request(method, path, json=body, headers=headers)


def route_id(route):
    return f"{route[0]} {route[1]}"


# --------------------------------------------------------------------------
# Seam 1: HTTP behaviour of main.app (no app-level auth; Caddy gates entry)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("route", ROUTES, ids=route_id)
def test_routes_answer_without_api_key(api_client_factory, route):
    client = api_client_factory(VALID_KEY)
    assert call(client, route).status_code == 200


@pytest.mark.parametrize("route", ROUTES, ids=route_id)
def test_routes_ignore_supplied_api_key(api_client_factory, route):
    client = api_client_factory(VALID_KEY)
    resp = call(client, route, headers={"X-API-Key": WRONG_KEY})
    assert resp.status_code == 200


def test_health_reports_ok(api_client_factory):
    client = api_client_factory(VALID_KEY)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_root_keeps_payload(api_client_factory):
    client = api_client_factory(VALID_KEY)
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json()["info"].startswith("This is a FastAPI application")


# --------------------------------------------------------------------------
# Seam 2: request_server() sends no API key (direct localhost call)
# --------------------------------------------------------------------------

def _utility_module():
    if _missing_module("pandas", _external_stub(
            "pandas", to_datetime=lambda *a, **k: None,
            read_csv=lambda *a, **k: object())) is not None:
        sys.modules["pandas"] = _external_stub(
            "pandas", to_datetime=lambda *a, **k: None,
            read_csv=lambda *a, **k: object())
    if _missing_module("tenacity", _external_stub("tenacity")) is not None:
        tenacity_mod = _external_stub("tenacity")
        asyncio_mod = _external_stub("tenacity.asyncio")
        tenacity_mod.asyncio = asyncio_mod
        sys.modules["tenacity"] = tenacity_mod
        sys.modules["tenacity.asyncio"] = asyncio_mod
    return importlib.import_module("pytick.utility.utility")


utility = _utility_module()


class FakeResponse:
    status_code = 200


class FakeAsyncClient:
    """httpx boundary fake: records client-level and call-level kwargs."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.client_kwargs = kwargs
        self.calls = []
        FakeAsyncClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return FakeResponse()

    async def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return FakeResponse()

    def sent_headers(self):
        method, _url, kwargs = self.calls[-1]
        headers = dict(self.client_kwargs.get("headers") or {})
        headers.update(kwargs.get("headers") or {})
        return method, headers


@pytest.fixture()
def captured_request_server(monkeypatch):
    FakeAsyncClient.instances.clear()
    monkeypatch.setenv("APP_API_KEY", VALID_KEY)
    monkeypatch.setattr(utility.httpx, "AsyncClient", FakeAsyncClient)
    return utility.request_server


def test_request_server_get_sends_no_api_key(captured_request_server):
    asyncio.run(captured_request_server(
        port=8000, endpoint="health", data={}, method="GET"))
    method, headers = FakeAsyncClient.instances[-1].sent_headers()
    assert method == "GET"
    assert "X-API-Key" not in headers


def test_request_server_post_sends_no_api_key(captured_request_server):
    asyncio.run(captured_request_server(
        port=8000, endpoint="gherkin", data={"gherkin": "x"}, method="POST"))
    method, headers = FakeAsyncClient.instances[-1].sent_headers()
    assert method == "POST"
    assert "X-API-Key" not in headers


# --------------------------------------------------------------------------
# Seam 3: Caddyfile + compose + .env_example configuration
# --------------------------------------------------------------------------

def load_compose():
    with open(REPO_ROOT / "docker-compose.yml") as f:
        return yaml.safe_load(f)


def caddyfile_text():
    return (REPO_ROOT / "Caddyfile").read_text()


CADDYFILE = caddyfile_text()

# route -> (upstream service, env var holding its key)
ROUTES_CADDY = {
    "ind": ("stockappind", "IND_API_KEY"),
    "us": ("stockappus", "US_API_KEY"),
    "dev": ("stockappdev", "DEV_API_KEY"),
}

APP_SERVICES = ["stockappind", "stockappus", "stockappdev"]


def test_caddyfile_site_is_plain_http_8080():
    assert "\n:8080 {" in "\n" + CADDYFILE


@pytest.mark.parametrize("route", sorted(ROUTES_CADDY))
def test_caddyfile_route_requires_its_env_key_and_proxies(route):
    upstream, env_var = ROUTES_CADDY[route]
    assert f"path /{route} /{route}/*" in CADDYFILE
    assert f"header X-API-Key {{${env_var}}}" in CADDYFILE
    assert f"uri strip_prefix /{route}" in CADDYFILE
    assert f"reverse_proxy {upstream}:8000" in CADDYFILE
    # authenticated handle comes before the 401 fallthrough for the route
    assert CADDYFILE.index(f"handle @{route}_auth") < CADDYFILE.index(
        f"handle @{route}_path")


def test_caddyfile_drops_client_key_before_proxying():
    assert CADDYFILE.count("header_up -X-API-Key") == len(ROUTES_CADDY)


def test_caddyfile_rejects_unauthenticated_per_route():
    assert CADDYFILE.count('respond "unauthorized" 401') == len(ROUTES_CADDY)


def test_caddy_service_is_sole_published_entrypoint():
    compose = load_compose()
    caddy = compose["services"]["caddy"]
    assert str(caddy.get("image", "")).startswith("caddy:")
    assert caddy.get("ports") == ["127.0.0.1:8080:8080"]
    assert any(str(v).startswith("./Caddyfile:")
               for v in caddy.get("volumes") or [])


@pytest.mark.parametrize("route", sorted(ROUTES_CADDY))
def test_caddy_service_requires_route_key_env(route):
    _upstream, env_var = ROUTES_CADDY[route]
    compose = load_compose()
    environment = compose["services"]["caddy"].get("environment") or {}
    # compose must fail closed when the key is unset
    assert environment.get(env_var) == f"${{{env_var}:?{env_var} must be set}}"


@pytest.mark.parametrize("service", APP_SERVICES)
def test_app_service_publishes_no_ports_and_needs_no_key(service):
    compose = load_compose()
    svc = compose["services"][service]
    assert "ports" not in svc
    environment = svc.get("environment") or {}
    assert "APP_API_KEY" not in environment
    assert svc.get("network_mode") is None


def test_redis_service_is_internal_only():
    compose = load_compose()
    redis_svc = compose["services"]["redis"]
    assert redis_svc.get("network_mode") is None
    assert "ports" not in redis_svc


def test_healthcheck_uses_no_api_key_header():
    compose = load_compose()
    test_cmd = compose["x-common-config"]["healthcheck"]["test"]
    command = " ".join(str(part) for part in test_cmd)
    assert "X-API-Key" not in command
    assert "APP_API_KEY" not in command
    assert "/health" in command


def env_example_values():
    values = {}
    for line in (REPO_ROOT / ".env_example").read_text().splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            values[key.strip()] = value.strip()
    return values


@pytest.mark.parametrize("route", sorted(ROUTES_CADDY))
def test_env_example_defines_route_key_placeholder(route):
    _upstream, env_var = ROUTES_CADDY[route]
    values = env_example_values()
    assert values.get(env_var), f".env_example must define {env_var}"

import json
import re
import tomllib
from pathlib import Path

import httpx
import pytest

from lemma_mcp import config
from lemma_mcp.auth import TokenStore
from lemma_mcp.config import (
    PRODUCTION,
    Target,
    chosen_environment,
    data_dir,
    environment_address,
    load_settings,
    resolve_target,
    save_environment,
    save_settings,
    saved_environment,
    state_dir,
)
from lemma_mcp.errors import LemmaError

PLUGIN = Path(__file__).parents[2]


def test_the_plugin_talks_to_production_lemma():
    assert PRODUCTION.api_url == "https://api.axiomatic-ai.com"
    assert PRODUCTION.conversation_url("c1") == "https://lemma.axiomatic.ai/en/lemma/c1"


def test_the_sign_in_lock_is_one_per_user_whatever_harness_runs(monkeypatch, tmp_path):
    monkeypatch.delenv("LEMMA_DATA_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "plugin"))
    assert data_dir() == Path.home() / ".lemma-mcp"

    monkeypatch.setenv("LEMMA_DATA_DIR", str(tmp_path / "chosen"))
    assert data_dir() == tmp_path / "chosen"


def test_the_manifests_and_the_package_carry_the_same_version():
    project = tomllib.loads((PLUGIN / "server" / "pyproject.toml").read_text())
    for folder in (".claude-plugin", ".antigravity-plugin", ".codex-plugin"):
        manifest = json.loads((PLUGIN / folder / "plugin.json").read_text())
        assert manifest["version"] == project["project"]["version"]


def test_settings_merge_persist_and_ignore_missing_or_corrupt_file(tmp_path: Path):
    assert load_settings(tmp_path) == {}

    save_settings(tmp_path, {"open_browser": False})
    save_settings(tmp_path, {"default_machine": "GPU"})
    assert load_settings(tmp_path) == {"open_browser": False, "default_machine": "GPU"}

    (tmp_path / "config.json").write_text("{not json", encoding="utf-8")
    assert load_settings(tmp_path) == {}


def test_settings_are_private_to_the_user_and_leave_no_temp_files(tmp_path: Path):
    save_settings(tmp_path, {"open_browser": False})

    assert (tmp_path / "config.json").stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


ADDRESS = "https://lemma.tenant.example"
DESCRIBED = {
    "auth_domain": "tenant.auth.example",
    "client_id": "tenant-client",
    "audience": "https://api.tenant.example",
    "api_url": "https://api.tenant.example/",
}


def never(_address: str):
    raise AssertionError("the environment was asked for its settings")


def unreachable(_address: str):
    raise httpx.ConnectError("no route")


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "production",
        " Production ",
        "https://lemma.axiomatic.ai/",
        "https://LEMMA.axiomatic.ai:443",
        "lemma.axiomatic.ai",
    ],
)
def test_production_is_the_default_and_is_never_looked_up(typed, tmp_path):
    assert resolve_target(typed, base=tmp_path, fetch=never) is PRODUCTION
    assert state_dir(PRODUCTION, tmp_path) == tmp_path


def test_the_environment_comes_from_the_server_setting_or_the_hook_option(monkeypatch, tmp_path):
    monkeypatch.setenv("LEMMA_ENV", "${user_config.environment}")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", ADDRESS)
    assert resolve_target(base=tmp_path, fetch=lambda _a: DESCRIBED).web_url == ADDRESS

    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT")
    monkeypatch.setenv("LEMMA_ENV", "production")
    assert resolve_target(base=tmp_path, fetch=never) is PRODUCTION


def test_a_lemma_env_left_in_the_shell_cannot_send_the_hook_to_another_lemma(monkeypatch, tmp_path):
    # Claude Code gives the server LEMMA_ENV from the option, but a hook inherits the shell's.
    monkeypatch.setenv("LEMMA_ENV", ADDRESS)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", "production")

    assert resolve_target(base=tmp_path, fetch=never) is PRODUCTION


def test_another_environment_describes_its_own_sign_in_and_api(tmp_path):
    asked = []

    def fetch(address: str):
        asked.append(address)
        return DESCRIBED

    target = resolve_target("lemma.tenant.example", base=tmp_path, fetch=fetch)

    assert asked == [ADDRESS]
    assert (target.name, target.domain, target.client_id) == (
        "lemma.tenant.example",
        "tenant.auth.example",
        "tenant-client",
    )
    assert (target.api_url, target.web_url) == ("https://api.tenant.example", ADDRESS)
    assert target.conversation_url("c1") == f"{ADDRESS}/en/lemma/c1"


def test_another_environment_shares_no_state_with_production_or_a_third(tmp_path):
    tenant = resolve_target(ADDRESS, base=tmp_path, fetch=lambda _a: DESCRIBED)
    other = resolve_target("https://lemma.other.example", base=tmp_path, fetch=lambda _a: DESCRIBED)

    homes = {state_dir(t, tmp_path) for t in (PRODUCTION, tenant, other)}
    assert len(homes) == 3
    assert state_dir(tenant, tmp_path) == tmp_path / "environments" / "lemma.tenant.example"


def test_a_sign_in_is_not_offered_to_a_different_sign_in_service(tmp_path, memory_keyring):
    tenant = resolve_target(ADDRESS, base=tmp_path, fetch=lambda _a: DESCRIBED)
    TokenStore(tenant, state_dir(tenant, tmp_path)).set("rt-tenant")

    moved = resolve_target(
        ADDRESS, base=tmp_path, fetch=lambda _a: {**DESCRIBED, "auth_domain": "elsewhere.example"}
    )

    assert TokenStore(moved, state_dir(moved, tmp_path)).get() is None
    assert TokenStore(PRODUCTION, tmp_path).get() is None
    assert TokenStore(tenant, state_dir(tenant, tmp_path)).get() == "rt-tenant"


def test_a_known_environment_still_works_when_its_address_cannot_be_reached(tmp_path):
    first = resolve_target(ADDRESS, base=tmp_path, fetch=lambda _a: DESCRIBED)

    assert resolve_target(ADDRESS, base=tmp_path, fetch=unreachable) == first
    assert resolve_target(ADDRESS, base=tmp_path, fetch=lambda _a: {"client_id": "x"}) == first
    assert resolve_target(ADDRESS, base=tmp_path, fetch=never, refresh=False) == first


def test_an_environment_never_seen_and_unreachable_says_what_to_check(tmp_path):
    with pytest.raises(LemmaError, match="lemma-plugin.json") as error:
        resolve_target(ADDRESS, base=tmp_path, fetch=unreachable)
    assert "production" in str(error.value)


@pytest.mark.parametrize(
    "described",
    [
        ["not", "an", "object"],
        {**DESCRIBED, "client_id": ""},
        {**DESCRIBED, "auth_domain": "https://tenant.auth.example/x"},
        {**DESCRIBED, "api_url": "http://api.tenant.example"},
        {**DESCRIBED, "api_url": "https://user:pw@api.tenant.example"},
    ],
)
def test_an_environment_that_describes_itself_badly_is_refused(described, tmp_path):
    with pytest.raises(LemmaError):
        resolve_target(ADDRESS, base=tmp_path, fetch=lambda _a: described)
    assert not (tmp_path / "environments").exists()


@pytest.mark.parametrize(
    "typed",
    [
        "http://lemma.tenant.example",
        "https://user:pw@lemma.tenant.example",
        "https://lemma.tenant.example/some/path",
        "https://lemma.tenant.example?x=1",
        "https://../etc",
        "demo environment",
        "stagin",
        "https://production",
        "https://staging",
        "https://localhost:8443",
    ],
)
def test_an_address_that_is_not_a_plain_https_host_is_refused(typed):
    with pytest.raises(LemmaError):
        environment_address(typed)


def test_the_claude_code_server_is_given_the_environment_the_user_set():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    server = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["lemma"]

    assert manifest["userConfig"]["environment"]["default"] == "production"
    assert server["env"]["LEMMA_ENV"] == "${user_config.environment}"


STAGING = Target(
    name="staging",
    domain="staging.auth.example",
    client_id="staging-client",
    audience="https://api.staging.example",
    api_url="https://api.staging.example",
    web_url="https://lemma.staging.example",
)


@pytest.mark.parametrize("typed", ["staging", " Staging ", "https://lemma.staging.example/"])
def test_an_environment_in_the_built_in_list_is_chosen_by_name_and_never_looked_up(
    typed, monkeypatch, tmp_path
):
    monkeypatch.setitem(config.ENVIRONMENTS, "staging", STAGING)

    assert resolve_target(typed, base=tmp_path, fetch=never) is STAGING
    assert state_dir(STAGING, tmp_path) == tmp_path / "environments" / "staging"
    assert STAGING.account != PRODUCTION.account


def test_a_name_that_is_not_built_in_lists_the_ones_that_are(monkeypatch, tmp_path):
    listed = {"production": PRODUCTION, "staging": STAGING}
    monkeypatch.setattr(config, "ENVIRONMENTS", listed)

    with pytest.raises(LemmaError, match="one of production, staging, or"):
        resolve_target("stagin", base=tmp_path, fetch=never)


def test_built_in_environments_are_usable_and_do_not_share_a_name_or_address():
    assert config.PRODUCTION.ready
    for name, target in config.ENVIRONMENTS.items():
        assert name == target.name and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name)
        if not target.ready:
            continue
        assert target.web_url.startswith("https://") and not target.web_url.endswith("/")
        assert target.api_url.startswith("https://") and not target.api_url.endswith("/")
    ready = [t.web_url for t in config.ENVIRONMENTS.values() if t.ready]
    assert len(set(ready)) == len(ready)


def test_environments_are_read_from_their_own_file_and_a_misspelt_value_is_refused(tmp_path):
    listed = tmp_path / "environments.json"
    listed.write_text(
        json.dumps({"staging": {k: v for k, v in vars(STAGING).items() if k != "name"}})
    )
    assert config.load_environments(listed) == {"staging": STAGING}

    listed.write_text(json.dumps({"staging": {"domian": "staging.auth.example"}}))
    with pytest.raises(TypeError):
        config.load_environments(listed)


def test_the_environments_file_ships_with_the_server():
    assert config.ENVIRONMENTS_FILE.is_file()
    assert config.PRODUCTION is config.ENVIRONMENTS["production"]


def test_an_environment_listed_with_placeholder_values_says_it_is_not_set_up(monkeypatch, tmp_path):
    unfinished = Target(**{**vars(STAGING), "name": "demo", "client_id": "<demo client id>"})
    listed = {"production": PRODUCTION, "staging": STAGING, "demo": unfinished}
    monkeypatch.setattr(config, "ENVIRONMENTS", listed)

    with pytest.raises(LemmaError, match="'demo' is not set up") as refused:
        resolve_target("demo", base=tmp_path, fetch=never)
    assert "production, staging, or" in str(refused.value)


@pytest.mark.parametrize("typed", ["https://production", "https://staging", "stag.ing"])
def test_an_address_can_never_pass_for_a_built_in_environment(typed, monkeypatch, tmp_path):
    monkeypatch.setitem(config.ENVIRONMENTS, "staging", STAGING)
    try:
        found = resolve_target(typed, base=tmp_path, fetch=lambda _a: DESCRIBED)
    except LemmaError:
        return
    homes = {state_dir(t, tmp_path) for t in (PRODUCTION, STAGING, found)}
    assert len(homes) == 3
    assert found.account not in (PRODUCTION.account, STAGING.account)


def test_the_saved_environment_is_read_only_when_asked_and_a_variable_wins(monkeypatch, tmp_path):
    monkeypatch.delenv("LEMMA_ENV", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", raising=False)
    save_environment("demo", base=tmp_path)

    assert chosen_environment(base=tmp_path) == ""
    assert chosen_environment(saved=True, base=tmp_path) == "demo"
    assert resolve_target(base=tmp_path, fetch=never, saved=True).name == "demo"
    assert resolve_target(base=tmp_path, fetch=never) is PRODUCTION

    monkeypatch.setenv("LEMMA_ENV", "staging")
    assert resolve_target(base=tmp_path, fetch=never, saved=True).name == "staging"


@pytest.mark.parametrize("content", [None, "", "not json", "[]", '{"environment": 3}'])
def test_a_missing_or_unreadable_saved_environment_means_none(tmp_path, content):
    if content is not None:
        (tmp_path / "antigravity.json").write_text(content)
    assert saved_environment(tmp_path) == ""

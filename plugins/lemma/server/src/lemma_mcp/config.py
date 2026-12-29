"""Where Lemma lives, how the plugin signs in to it, where it keeps its sign-in lock, and
persistent plugin settings.

The environments the plugin knows by name are in ``environments.json``. One that is not listed there
is named by its Lemma web address, and describes its own sign-in and API at
``<address>/.well-known/lemma-plugin.json``."""

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import LemmaError

CONFIG_FILENAME = "config.json"
# Antigravity has no plugin options, so the environment its user chose is saved here, in the data
# folder rather than any one environment's, since it says which environment's folder to use.
ANTIGRAVITY_FILENAME = "antigravity.json"
# Codex has no plugin options either. Its settings, run watchers and environment choice are its own.
CODEX_FILENAME = "codex.json"
CODEX_DIRNAME = "codex"
ENVIRONMENTS_FILE = Path(__file__).with_name("environments.json")
ENVIRONMENT_FILENAME = "environment.json"
ENVIRONMENTS_DIRNAME = "environments"
DISCOVERY_PATH = "/.well-known/lemma-plugin.json"
# Claude Code hands its hooks the plugin option and its MCP server the same value as LEMMA_ENV.
# The option is read first, so a LEMMA_ENV left in the shell, which only the hooks would see,
# cannot send them to a different Lemma than the server. Antigravity sets LEMMA_ENV alone.
ENVIRONMENT_VARS = ("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", "LEMMA_ENV")
DISCOVERY_TIMEOUT_SECONDS = 10
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


@dataclass(frozen=True)
class Target:
    name: str
    domain: str
    client_id: str
    audience: str
    api_url: str
    web_url: str

    def conversation_url(self, conversation_id: str) -> str:
        return f"{self.web_url}/en/lemma/{conversation_id}"

    @property
    def ready(self) -> bool:
        """Whether every value is filled in. An environment listed with ``<placeholder>``
        values is known by name but cannot be used yet."""
        return all(value and "<" not in value for value in vars(self).values())

    @property
    def account(self) -> str:
        """What the sign-in is stored under. Outside production it names the sign-in service
        too, so a token is only ever sent back to the service that issued it."""
        return self.name if self.name == PRODUCTION_NAME else f"{self.name}+{self.domain}"


PRODUCTION_NAME = "production"


def load_environments(path: Path = ENVIRONMENTS_FILE) -> dict[str, Target]:
    """Every Lemma the plugin knows by name, from ``environments.json`` beside this module: one
    entry per environment, keyed by the name the user types. See CONTRIBUTING.md to add one."""
    listed = json.loads(path.read_text(encoding="utf-8"))
    return {name: Target(name=name, **values) for name, values in listed.items()}


ENVIRONMENTS = load_environments()
PRODUCTION = ENVIRONMENTS[PRODUCTION_NAME]


def data_dir() -> Path:
    """Where the sign-in lock lives: one per user, like the keychain token it guards, so every
    process that refreshes that token takes the same lock."""
    chosen = os.environ.get("LEMMA_DATA_DIR")
    return Path(chosen) if chosen else Path.home() / ".lemma-mcp"


def state_dir(target: Target, base: Path | None = None) -> Path:
    """Where one environment keeps its sign-in, settings and run records. Production keeps the
    folder it always had; every other environment gets its own, so nothing is shared."""
    root = base if base is not None else data_dir()
    return root if target.name == PRODUCTION_NAME else root / ENVIRONMENTS_DIRNAME / target.name


def harness() -> str:
    """The harness running the plugin, as its manifest names it; "" under Claude Code."""
    return os.environ.get("LEMMA_HARNESS", "").strip().lower()


def codex_dir(target: Target) -> Path:
    """Where Codex keeps one environment's settings and run watchers, apart from other
    harnesses'. The sign-in lock stays in ``state_dir``, shared with them."""
    return state_dir(target) / CODEX_DIRNAME


def environment_file() -> str:
    """The file this harness saves its environment in."""
    return CODEX_FILENAME if harness() == "codex" else ANTIGRAVITY_FILENAME


def environment_override() -> str:
    """The environment set by an environment variable or plugin option, or "" for none."""
    for name in ENVIRONMENT_VARS:
        value = os.environ.get(name, "").strip()
        # An option the harness did not fill in arrives as its own placeholder.
        if value and not value.startswith("${"):
            return value
    return ""


def saved_environment(base: Path | None = None) -> str:
    """The environment saved with the configure tool, or "" for none."""
    path = (base if base is not None else data_dir()) / environment_file()
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("environment", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return value.strip() if isinstance(value, str) else ""


def save_environment(typed: str, base: Path | None = None) -> None:
    """Save the environment Antigravity or Codex starts in, "" meaning production."""
    root = base if base is not None else data_dir()
    write_json_atomic(root / environment_file(), {"environment": typed.strip()})


def chosen_environment(*, saved: bool = False, base: Path | None = None) -> str:
    """What the user set as the environment, or "" for none. An environment variable or plugin
    option wins; ``saved`` falls back on Antigravity's saved choice, which only Antigravity's
    server and hook read, so a choice made there never moves Claude Code."""
    return environment_override() or (saved_environment(base) if saved else "")


def _https_host(url: str, what: str) -> tuple[str, int | None]:
    """The host and port of an https URL that carries nothing else."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise LemmaError(f"{what} is not a valid address: {url}") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        raise LemmaError(f"{what} must start with https://: {url}")
    if not HOSTNAME.fullmatch(host) or parts.username is not None or parts.password is not None:
        raise LemmaError(f"{what} is not a valid address: {url}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise LemmaError(f"{what} must be an address with no path: {url}")
    return host, None if port == 443 else port


def _choices() -> str:
    usable = ", ".join(name for name, target in ENVIRONMENTS.items() if target.ready)
    return f"The plugin's environment setting is one of {usable}, or the web address of your Lemma."


def named_environment(typed: str) -> Target | None:
    """The built-in environment the user typed by name or by its web address, "" meaning
    production; None if it is not one of them."""
    text = typed.strip()
    if not text:
        return PRODUCTION
    if "://" not in text and "." not in text:
        return find_choice(ENVIRONMENTS, text)
    try:
        address = environment_address(text)
    except LemmaError:
        return None
    return next((t for t in ENVIRONMENTS.values() if t.web_url == address), None)


def environment_address(typed: str) -> str:
    """The https address the user typed, in one spelling: lower case, no default port, no
    trailing slash. Its host has a dot, which no built-in name has, so an environment found by
    address can never take the name, sign-in or folder of a built-in one."""
    text = typed.strip()
    if "://" not in text and "." not in text:
        raise LemmaError(f"There is no Lemma environment named '{text}'. {_choices()}")
    host, port = _https_host(text if "://" in text else f"https://{text}", "The Lemma environment")
    if "." not in host:
        raise LemmaError(
            f"The Lemma environment must be a full host name, such as lemma.example.com: {text}"
        )
    return f"https://{host}" if port is None else f"https://{host}:{port}"


def fetch_environment(address: str) -> Any:
    """What an environment says about itself. Redirects are refused: the address the user chose
    must answer for itself."""
    response = httpx.get(
        address + DISCOVERY_PATH, timeout=DISCOVERY_TIMEOUT_SECONDS, follow_redirects=False
    )
    response.raise_for_status()
    return response.json()


def _described_target(address: str, described: Any) -> Target:
    """The target an environment's own description gives, or ValueError if it is unusable."""
    if not isinstance(described, dict):
        raise ValueError("it is not a JSON object")
    fields = {}
    for key in ("auth_domain", "client_id", "audience", "api_url"):
        value = described.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} is missing")
        fields[key] = value.strip()
    if not HOSTNAME.fullmatch(fields["auth_domain"].lower()):
        raise ValueError("auth_domain must be a host name")
    try:
        _https_host(fields["api_url"], "api_url")
    except LemmaError as e:
        raise ValueError(str(e)) from None
    host = urlsplit(address).netloc
    return Target(
        name=host.replace(":", "-"),
        domain=fields["auth_domain"].lower(),
        client_id=fields["client_id"],
        audience=fields["audience"],
        api_url=fields["api_url"].rstrip("/"),
        web_url=address,
    )


def resolve_target(
    typed: str | None = None,
    *,
    base: Path | None = None,
    fetch: Any = fetch_environment,
    refresh: bool = True,
    saved: bool = False,
) -> Target:
    """The environment the user chose: one built in, by name, or one read from its own address
    and remembered, so it still works when that address cannot be reached. ``refresh=False``
    uses what is remembered without asking again; ``saved`` is as for ``chosen_environment``."""
    chosen = chosen_environment(saved=saved, base=base) if typed is None else typed
    built_in = named_environment(chosen)
    if built_in is not None:
        if not built_in.ready:
            raise LemmaError(
                f"The Lemma environment '{built_in.name}' is not set up in this version of the "
                f"plugin yet. {_choices()}"
            )
        return built_in
    address = environment_address(chosen)
    host = urlsplit(address).netloc
    root = base if base is not None else data_dir()
    remembered = root / ENVIRONMENTS_DIRNAME / host.replace(":", "-") / ENVIRONMENT_FILENAME

    def from_memory() -> Target | None:
        try:
            return _described_target(address, json.loads(remembered.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    if not refresh and (known := from_memory()) is not None:
        return known
    try:
        described = fetch(address)
        target = _described_target(address, described)
    except (httpx.HTTPError, ValueError) as e:
        if (known := from_memory()) is not None:
            return known
        raise LemmaError(
            f"The Lemma environment at {address} could not be set up: {address}{DISCOVERY_PATH} "
            f"did not give its settings ({e}). {_choices()}"
        ) from None
    with contextlib.suppress(OSError):
        write_json_atomic(remembered, described)
    return target


def choice_key(label: str) -> str:
    """A setting's value with case, spaces and punctuation removed, for matching what users type."""
    return "".join(re.findall(r"[a-z0-9]+", label.lower()))


def find_choice[V](choices: dict[str, V], typed: str | None) -> V | None:
    """The choice whose label matches what the user typed, or None."""
    wanted = choice_key(typed or "")
    return next((value for label, value in choices.items() if choice_key(label) == wanted), None)


def load_settings(data_dir: Path) -> dict[str, Any]:
    """Read saved plugin settings from ``data_dir/config.json``; empty if missing or invalid."""
    path = data_dir / CONFIG_FILENAME
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON to ``path`` atomically via a private temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_settings(data_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge ``updates`` into ``data_dir/config.json`` atomically and return the stored settings."""
    merged = {**load_settings(data_dir), **updates}
    write_json_atomic(data_dir / CONFIG_FILENAME, merged)
    return merged

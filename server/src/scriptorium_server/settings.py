"""The server's settings: one TOML file, shown and changed through the admin
command.

Every setting is defined once below, with its default, the check a value
must pass and a one-line explanation. The file holds only the values that
differ from the defaults. Its path is the SCRIPTORIUM_SETTINGS environment
variable, else /etc/scriptorium/settings.toml. Two settings can also come
from the environment (ENVIRONMENT), so a container deployment sets them in

one place: SCRIPTORIUM_DATABASE_ADDRESS (with the database password) and
SCRIPTORIUM_GROBID_ADDRESS (GROBID's container). The file can hold keys for
outside sources, so it is written readable by its owner only, and secret
values are shown as "set" or "not set".

Each setting also says when a change takes effect (`effect`) and whether
an admin may change it through the admin menu (`host` settings and secrets
are changed with the admin command on the host only: the first say where
the installation's parts are, the second would pass through an agent's
conversation).
"""

import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scriptorium_server.access import OPEN_LICENCES, Policy
from scriptorium_server.sources.crossref import ADMISSIBLE, DEFAULT_ADMITTED

DEFAULT_PATH = Path("/etc/scriptorium/settings.toml")
DATABASE_ENV = "SCRIPTORIUM_DATABASE_ADDRESS"
# Settings an environment variable, when set, overrides.
ENVIRONMENT = {"database.address": DATABASE_ENV, "grobid.address": "SCRIPTORIUM_GROBID_ADDRESS"}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
EVERY_DAY = "daily"


AT_ONCE = "at once"
NEXT_RUN = "at the next run"
RESTART = "when the server and the worker restart"


class SettingsError(ValueError):
    """An unknown setting name, or a value its setting does not accept."""


@dataclass(frozen=True)
class Setting:
    name: str  # "section.key"
    default: str | int
    explanation: str
    check: Callable[[str | int], bool] = lambda value: True
    accepts: str = ""  # what a valid value is, for the error message
    secret: bool = False
    effect: str = RESTART  # when a changed value takes effect
    host: bool = False  # changed on the host only: where the installation's parts are, who
    #                     is let in, and how long backups are kept


def _types(value) -> tuple[str, ...]:
    return tuple(part.strip() for part in str(value).split(",") if part.strip())


def admitted_types(current: "Settings") -> tuple[str, ...]:
    """The Crossref types the collection admits (collection.admitted_types)."""
    return _types(current["collection.admitted_types"])


def open_licences(current: "Settings") -> tuple[str, ...]:
    """The licences that count as open (licences.open)."""
    return _types(current["licences.open"])


def policy(current: "Settings") -> Policy:
    """The institution's policy on the three layers (access.py)."""
    return Policy(open_licences(current), str(current["metadata.access"]),
                  str(current["extractions.access"]), str(current["reproductions.access"]))


ACQUISITION_SOURCES = ("pmc", "s2orc")


def _acquisition_sources(value) -> bool:
    names = [n.strip() for n in str(value).split(",")]
    return names == ["off"] or (bool(names) and all(n in ACQUISITION_SOURCES for n in names))


def acquisition_sources(current) -> tuple[str, ...]:
    """The sources the setting acquisition.sources names; none for `off`."""
    names = [n.strip() for n in str(current["acquisition.sources"]).split(",")]
    return () if names == ["off"] else tuple(n for n in ACQUISITION_SOURCES if n in names)


def _between(low: int, high: int) -> Callable[[int], bool]:
    return lambda value: low <= value <= high


def _absolute(value: str) -> bool:
    return value.startswith("/")


def _email_or_empty(value: str) -> bool:
    return value == "" or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value) is not None


SETTINGS: tuple[Setting, ...] = (
    Setting("database.address", "postgresql:///scriptorium",
            "Where the PostgreSQL database is. The default is the local database"
            " `scriptorium`, entered as the account the server runs as. The environment"
            " variable SCRIPTORIUM_DATABASE_ADDRESS, when set, takes its place.",
            lambda v: v.startswith(("postgresql://", "postgres://")),
            "an address starting with postgresql://", host=True),
    Setting("data.folder", "/srv/scriptorium",
            "Folder for PDFs, the holding area for uploaded PDFs, parsed extractions and run"
            " folders.", _absolute, "an absolute path", host=True),
    Setting("backup.folder", "/srv/scriptorium/backups",
            "Folder the backup writes to.", _absolute, "an absolute path", host=True),
    Setting("backup.days_kept", 14,
            "Backups older than this many days are removed.", _between(1, 3650),
            "a whole number from 1 to 3650", effect=NEXT_RUN, host=True),
    Setting("backup.day", "monday",
            "Day of the week on which the worker writes the backup, at the hour of"
            " surveillance.hour and after the surveillance of that day. `off` switches the"
            " scheduled backup off (one can still be started by hand).",
            lambda v: v in DAYS or v == "off",
            "a day of the week in lower case, e.g. monday, or off", effect=AT_ONCE),
    Setting("surveillance.day", "monday",
            "When the worker surveils the subscribed venues: a day of the week for one run"
            " a week, or `daily` for a run every day. `off` switches the scheduled"
            " surveillance off (a run can still be started by hand).",
            lambda v: v in DAYS or v in (EVERY_DAY, "off"),
            "a day of the week in lower case, e.g. monday, or daily, or off", effect=AT_ONCE),
    Setting("surveillance.hour", 3,
            "Hour of the day (0-23, server time) at which the surveillance starts, and the"
            " backup on its day.",
            _between(0, 23), "a whole number from 0 to 23", effect=AT_ONCE),
    Setting("surveillance.window_days", 90,
            "How many days back, by publication date, each surveillance run asks the venues for."
            " Papers already held are skipped, so a wide window costs little and catches"
            " papers the source lists or labels late.", _between(7, 3650),
            "a whole number from 7 to 3650", effect=NEXT_RUN),
    Setting("surveillance.max_cost", 1,
            "A surveillance run stops asking the source once its requests have cost this many US"
            " dollars; the next run takes up what was left.", _between(1, 1000),
            "a whole number from 1 to 1000", effect=NEXT_RUN),
    Setting("surveillance.parallel", 8,
            "How many requests a surveillance run sends to the source at once.", _between(1, 16),
            "a whole number from 1 to 16", effect=NEXT_RUN),
    Setting("acquisition.sources", "pmc,s2orc",
            "The sources the worker asks, after each week's surveillance, for the text of"
            " items that have no extractions: pmc (PubMed Central's open-data bucket),"
            " s2orc (Semantic Scholar's full-text dataset; needs sources.s2_api_key)."
            " Names separated by commas; `off` asks none.", _acquisition_sources,
            "pmc, s2orc, both separated by a comma, or off", effect=NEXT_RUN),
    Setting("acquisition.retry_days", 30,
            "An item whose text a source did not hold is looked for there again after this"
            " many days.", _between(1, 3650), "a whole number from 1 to 3650", effect=NEXT_RUN),
    Setting("acquisition.max_texts", 50000,
            "The most texts one run fetches from PubMed Central; the next run takes up what"
            " was left.", _between(1, 10_000_000), "a whole number from 1 to 10000000",
            effect=NEXT_RUN),
    Setting("login.issuer", "",
            "Address of the OpenID Connect provider members log in at, e.g."
            " https://auth.example.org/realms/lab. Anyone the provider lets log in becomes"
            " a member at their first request. Empty: nobody can be served.",
            lambda v: v == "" or v.startswith("https://"),
            "an address starting with https://, or empty", effect=AT_ONCE, host=True),
    Setting("login.client_id", "scriptorium-mcp",
            "The client id the provider knows the members' agent apps by (a public client"
            " with PKCE). The server accepts only tokens issued to it. Several ids are"
            " separated by spaces.",
            lambda v: bool(str(v).strip()), "one or more client ids", effect=AT_ONCE,
            host=True),
    Setting("login.audience", "scriptorium-api",
            "The audience a token must name to be accepted here; the provider adds it"
            " to the tokens of the client above.",
            lambda v: bool(str(v).strip()), "an audience name", effect=AT_ONCE, host=True),
    Setting("limits.per_request", 1000,
            "The most items or passages one request may ask for.", _between(1, 100_000),
            "a whole number from 1 to 100000", effect=AT_ONCE),
    Setting("limits.requests_per_minute", 120,
            "The most requests one member may send in a minute.", _between(1, 100_000),
            "a whole number from 1 to 100000", effect=AT_ONCE),
    Setting("limits.upload_megabytes", 100,
            "The largest PDF a member may upload, in megabytes.", _between(1, 2000),
            "a whole number from 1 to 2000", effect=AT_ONCE),
    Setting("limits.upload_pages", 500,
            "The most pages an uploaded PDF may have. A longer PDF is not read: no full"
            " text is made from it, and the member is told why. Its publication is still"
            " added when the upload names it by a DOI or arXiv ID.", _between(1, 100_000),
            "a whole number from 1 to 100000", effect=AT_ONCE),
    Setting("limits.uploads_per_day", 500,
            "The most PDFs one member may upload in a day.", _between(1, 100_000),
            "a whole number from 1 to 100000", effect=AT_ONCE),
    Setting("licences.open", ", ".join(OPEN_LICENCES),
            "The licences that count as open, as the source (OpenAlex) names them,"
            " separated by commas. An item whose publication carries one of them is open:"
            " what is extracted from it may be read by every member. Any other item is"
            " closed. The licence itself is kept with each item, so a change here takes"
            " effect at once. Empty: no item is open.",
            lambda v: all(re.fullmatch(r"[a-z0-9.-]+", t) for t in _types(v)),
            "a comma-separated list of licence names (small letters, digits, hyphens)",
            effect=AT_ONCE),
    Setting("metadata.access", "open",
            "Who is given the abstract of an item: open (every member) or closed (every"
            " member when the publication's licence is open, otherwise only a member who"
            " uploaded a reproduction of it). Title, authors, venue, year and identifiers"
            " always go to every member. Takes effect at once.",
            lambda v: v in ("open", "closed"), "open or closed", effect=AT_ONCE),
    Setting("extractions.access", "closed",
            "Who is given an item's extractions (its passages): open (every member) or"
            " closed (every member when the publication's licence is open, otherwise only"
            " a member who uploaded a reproduction of it). Takes effect at once.",
            lambda v: v in ("open", "closed"), "open or closed", effect=AT_ONCE),
    Setting("reproductions.access", "closed",
            "Who is given a held reproduction (a PDF) of an item, where the server hands"
            " them out at all (reproductions.download): open (every member) or closed"
            " (every member when the publication's licence is open, otherwise only a"
            " member who uploaded a reproduction of it). Takes effect at once.",
            lambda v: v in ("open", "closed"), "open or closed", effect=AT_ONCE),
    Setting("collection.admitted_types", ", ".join(DEFAULT_ADMITTED),
            "The kinds of publication members may bring into the collection by a lookup,"
            " a .bib import or a PDF upload, as Crossref names them, separated by commas."
            " A publication of any other kind is never added. May name: "
            + ", ".join(ADMISSIBLE) + ". An arXiv preprint counts as posted-content."
            " Takes effect at once; items already held are not removed.",
            lambda v: bool(_types(v)) and all(t in ADMISSIBLE for t in _types(v)),
            "a comma-separated list of Crossref types", effect=AT_ONCE),
    Setting("reproductions.download", "on",
            "Whether the server hands held PDFs to members. Set to off where members may"
            " not receive them; extractions stay searchable. Takes effect at once.",
            lambda v: v in ("on", "off"), "on or off", effect=AT_ONCE),
    Setting("reproductions.storage", "all",
            "Which uploaded PDFs the server keeps once their extractions are made: all, open"
            " (only those of publications with an open licence) or off (none). A PDF"
            " that is not kept is deleted when its passages are stored; the extractions"
            " stay. Applies to PDFs processed from then on; `scriptorium reproductions discard`"
            " deletes the held PDFs the setting does not keep.",
            lambda v: v in ("all", "open", "off"), "all, open or off", effect=AT_ONCE),
    Setting("reproductions.upload", "on",
            "Whether the server accepts PDFs from members (donations). Takes effect at"
            " once.", lambda v: v in ("on", "off"), "on or off", effect=AT_ONCE),
    Setting("embedding.batch_size", 32,
            "How many texts the embedding model takes at once. Larger is faster and uses"
            " more GPU memory.", _between(1, 1024), "a whole number from 1 to 1024",
            effect="within a minute"),
    Setting("embedding.when_idle", "on",
            "Whether the worker, when no job waits, embeds the items and passages that"
            " have no vector yet. Set to off to pause it (for instance to leave the GPU"
            " to others); it takes effect within a minute, without a restart.",
            lambda v: v in ("on", "off"), "on or off", effect="within a minute"),
    Setting("grobid.address", "http://127.0.0.1:8070",
            "Where GROBID, the program that parses PDFs, answers. The environment"
            " variable SCRIPTORIUM_GROBID_ADDRESS, when set, takes its place.",
            lambda v: v.startswith(("http://", "https://")),
            "an address starting with http:// or https://", host=True),
    Setting("web.address", "",
            "The server's public address, as members type it in a browser, e.g."
            " https://scriptorium.example.org. Signing in to the web page sends members back"
            " to <address>/auth/callback, so the sign-in provider must know that address."
            " Empty: the web page cannot sign anyone in.",
            lambda v: v == "" or v.startswith(("https://", "http://")),
            "empty, or an address starting with https://", host=True),
    Setting("web.client_id", "",
            "The web page's client at the login provider (login.issuer), with the standard"
            " flow: a confidential client of its own, or a public one."
            " Empty: the web page cannot sign anyone in.", host=True),
    Setting("web.client_secret", "",
            "That client's secret. Empty for a public client, which signs in with PKCE alone.",
            secret=True),
    Setting("web.callback", "",
            "The address the sign-in provider sends the browser back to, when it is not"
            " <web.address>/auth/callback: an address the provider already knows for the"
            " client, from which the browser is passed on to <web.address>/auth/callback."
            " Empty: <web.address>/auth/callback.",
            lambda v: v == "" or v.startswith(("https://", "http://")),
            "empty, or an address starting with https:// or http://", host=True),
    Setting("web.session_hours", 12,
            "How long a sign-in to the web page lasts, in hours.", _between(1, 720),
            "a whole number from 1 to 720", effect=AT_ONCE),
    Setting("sources.contact_email", "",
            "Contact address sent to Crossref and OpenAlex with each request, which they"
            " ask of regular users. Empty sends none.", _email_or_empty,
            "an email address, or empty"),
    Setting("sources.openalex_api_key", "",
            "OpenAlex API key, for surveilling journals (OpenAlex charges per request"
            " beyond a small free daily allowance).", secret=True),
    Setting("sources.s2_api_key", "",
            "Semantic Scholar API key: for abstracts, and for the one request a week that"
            " lists the full-text dataset's changes (acquisition).", secret=True),
    Setting("sources.elsevier_api_key", "", "Elsevier API key for Scopus (abstracts).",
            secret=True),
    Setting("sources.elsevier_insttoken", "",
            "Elsevier institutional token, needed for Scopus outside the university"
            " network.", secret=True),
    Setting("sources.springer_api_key", "", "Springer Nature API key (abstracts).",
            secret=True),
)
_BY_NAME = {s.name: s for s in SETTINGS}
RETIRED = {"login.keys"}  # settings of earlier versions: ignored where a file still names them
# Settings that were renamed: a file that still uses the old name sets the new one.
RENAMED = {"files.pdf_storage": "reproductions.storage", "files.pdf_upload": "reproductions.upload",
           "files.pdf_download": "reproductions.download"}


class Settings:
    """The settings in force: every defined setting, by its full name."""

    def __init__(self, values: dict[str, str | int], path: Path | None = None):
        self._values = values
        self.path = path  # the file they were read from

    def __getitem__(self, name: str) -> str | int:
        return self._values[name]

    def with_value(self, name: str, value: str | int) -> "Settings":
        """These settings with one value changed (nothing is written)."""
        return Settings({**self._values, name: value}, self.path)

    def section(self, section: str) -> dict[str, str | int]:
        """One section's settings by their short names, e.g. the keys of "sources"."""
        prefix = section + "."
        return {n.removeprefix(prefix): v for n, v in self._values.items()
                if n.startswith(prefix)}


def settings_path(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get("SCRIPTORIUM_SETTINGS") or DEFAULT_PATH)


def _valid(setting: Setting, value) -> str | int:
    """The value in the setting's type, or SettingsError saying what is accepted."""
    kind = type(setting.default)
    if kind is int and isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        value = int(value.strip())
    wrong_type = type(value) is not kind  # a bool is not a whole number here
    if wrong_type or not setting.check(value):
        accepts = setting.accepts or ("a whole number" if kind is int else "text")
        raise SettingsError(f"{setting.name} must be {accepts}; got {value!r}")
    return value


def _read(path: Path) -> dict[str, str | int]:
    """The values the file sets, by full name; every one checked."""
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise SettingsError(f"{path} is not valid TOML: {exc}") from exc
    values = {}
    for section, entries in data.items():
        if not isinstance(entries, dict):
            raise SettingsError(f"{path}: {section!r} is outside a section")
        for key, value in entries.items():
            name = f"{section}.{key}"
            if name in RETIRED:
                continue
            if name in RENAMED:
                if RENAMED[name] in values:  # the new name, where the file has both, stands
                    continue
                name = RENAMED[name]
            if name not in _BY_NAME:
                raise SettingsError(f"{path}: unknown setting {name!r}")
            values[name] = _valid(_BY_NAME[name], value)
    return values


def load(path: str | os.PathLike | None = None) -> Settings:
    """The settings in force: the file's values over the defaults. A file
    with an unknown name or an unacceptable value is refused, naming it."""
    source = settings_path(path)
    values = {s.name: s.default for s in SETTINGS} | _read(source)
    for name, variable in ENVIRONMENT.items():
        if value := os.environ.get(variable):
            values[name] = _valid(_BY_NAME[name], value)
    return Settings(values, source)


def check_value(name: str, value: str | int) -> str | int:
    """The value in the setting's type; SettingsError for an unknown name
    or a value the setting does not accept."""
    if name not in _BY_NAME:
        raise SettingsError(f"unknown setting {name!r}; `settings show` lists them")
    return _valid(_BY_NAME[name], value)


def _shown(setting: Setting, value: str | int) -> str:
    if setting.secret:
        return "set" if value else "not set"
    if setting.name == "database.address":  # a password in the address is not shown
        return re.sub(r"(://[^:/@]+):[^@]*@", r"\1:***@", str(value))
    return str(value)


def show(path: str | os.PathLike | None = None) -> list[tuple[str, str, str]]:
    """(name, value, explanation) for every setting, in the order defined;
    secret values appear as "set" or "not set"."""
    current = load(path)
    return [(s.name, _shown(s, current[s.name]), s.explanation) for s in SETTINGS]


def describe(path: str | os.PathLike | None = None) -> list[dict]:
    """Every setting as the admin menu shows it: name, value (a secret as
    "set" or "not set"), default, what it does, what a value must be, when
    a change takes effect, and whether the menu may change it."""
    current = load(path)
    out = []
    for s in SETTINGS:
        kind = "a whole number" if isinstance(s.default, int) else "text"
        out.append({
            "name": s.name, "value": _shown(s, current[s.name]),
            "default": "not set" if s.secret else _shown(s, s.default),
            "explanation": s.explanation, "accepts": s.accepts or kind,
            "takes_effect": s.effect,
            "changed_here": menu_may_change(s.name),
            **({} if menu_may_change(s.name) else {"changed": HOST_ONLY})})
    return out


HOST_ONLY = "on the host only, with `scriptorium settings set <name> <value>`"


def menu_may_change(name: str) -> bool:
    """Whether an admin may change this setting through the admin menu."""
    setting = _BY_NAME.get(name)
    return setting is not None and not setting.secret and not setting.host


def shown(name: str, value: str | int) -> str:
    """A setting's value as it may be displayed."""
    return _shown(_BY_NAME[name], value)


def _toml_value(value: str | int) -> str:
    if isinstance(value, int):
        return str(value)
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    if re.search(r"[\x00-\x1f\x7f]", escaped):
        raise SettingsError("a value cannot hold line breaks or control characters")
    return f'"{escaped}"'


def set_value(name: str, value: str | int, path: str | os.PathLike | None = None) -> None:
    """Change one setting in the file (created if missing, readable by its
    owner only). Setting the default removes the entry. SettingsError for
    an unknown name or a value the setting does not accept."""
    if name not in _BY_NAME:
        raise SettingsError(f"unknown setting {name!r}; `settings show` lists them")
    target = settings_path(path)
    values = _read(target)
    values[name] = _valid(_BY_NAME[name], value)
    lines: list[str] = []
    section = None
    for setting in SETTINGS:  # the file follows the order of definition
        if setting.name not in values or values[setting.name] == setting.default:
            continue
        head, key = setting.name.split(".", 1)
        if head != section:
            lines += ([""] if lines else []) + [f"[{head}]"]
            section = head
        lines.append(f"{key} = {_toml_value(values[setting.name])}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)

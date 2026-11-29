"""Library tables of KiCad: the symbol, footprint and design block libraries.

The rules come from KiCad 10 (``common/paths.cpp``, ``common/env_vars.cpp``,
``common/settings/common_settings.cpp``, ``common/libraries/``,
``KIwxExpandEnvVars`` in ``common/common.cpp``). This module is an own
implementation of these rules.

- The global tables are in the configuration directory of the KiCad version,
  for example ``~/.config/kicad/10.0/sym-lib-table``. The project tables are
  next to the ``.kicad_pro`` file.
- KiCad reads the global table, then the project table. When more than one
  library has the same name, KiCad uses the last one (``active_rows``): a
  library of the project table replaces a library of the global table.
- A row of the type "Table" holds a nested table. The default global table of
  KiCad 10 has only such a row, to the table of the KiCad installation.
- A URI can hold path variables: ``${KICAD10_SYMBOL_DIR}``, ``${KIPRJMOD}``
  and others.
"""

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import InputError
from ..parsers.kicad_versions import version_numbers
from ..parsers.sexpr import SExprError, parse
from .kicad_text import KiCadEncodingError, read_as_kicad, read_kicad_json
from .kicad_version import stock_library_dir, system_data_dir

# The file name of each table kind, and the head of its S-expression.
TABLE_FILES = {
    "symbol": "sym-lib-table",
    "footprint": "fp-lib-table",
    "design_block": "design-block-lib-table",
}
_TABLE_HEADS = {
    "symbol": "sym_lib_table",
    "footprint": "fp_lib_table",
    "design_block": "design_block_lib_table",
}
# The type of a row that holds a nested table.
NESTED_TABLE = "Table"

# The path variables of KiCad, with the stock directory of each in the
# installation ("<NAME>" gets the major version, for example KICAD10_SYMBOL_DIR).
_STOCK_DIRS = {
    "SYMBOL_DIR": "symbols",
    "FOOTPRINT_DIR": "footprints",
    "DESIGN_BLOCK_DIR": "blocks",
    "3DMODEL_DIR": "3dmodels",
    "TEMPLATE_DIR": "template",
}
# A variable of an other version of KiCad gives the value of this version.
# KiCad has these aliases only (KIwxExpandEnvVars), not for the design blocks
# and the templates.
_ALIASES = (
    (re.compile(r"KICAD\d+_3DMODEL_DIR|.*KISYS3DMOD.*"), "3DMODEL_DIR"),
    (re.compile(r"KICAD\d+_SYMBOL_DIR|KICAD_SYMBOL_DIR"), "SYMBOL_DIR"),
    (re.compile(r"KICAD\d+_FOOTPRINT_DIR"), "FOOTPRINT_DIR"),
    (re.compile(r"KICAD\d+_3RD_PARTY"), "3RD_PARTY"),
)
_VARIABLE_CHARS = re.compile(r"[A-Za-z0-9_:]*")
# The names of the variables in a URI: ${NAME}, $(NAME), %NAME% and $NAME.
_URI_VARIABLE = re.compile(r"\$\{([\w:]+)\}|\$\(([\w:]+)\)|%([\w:]+)%|\$([\w:]+)")


class LibraryTableError(InputError):
    """The KiCad version or a library table cannot be read."""


@dataclass(frozen=True)
class KicadEnvironment:
    """The directories and the path variables of one KiCad version."""

    major: int
    minor: int
    config_dir: Path
    variables: dict[str, str]
    # The stock library folder of the installation, or None when it is not known.
    stock_dir: Path | None = None

    @property
    def version_dir(self) -> str:
        """The name of the version directory, for example "10.0"."""
        return f"{self.major}.{self.minor}"


@dataclass
class LibraryRow:
    """One library of a library table."""

    name: str
    type: str
    uri: str
    options: str
    description: str
    disabled: bool
    hidden: bool
    scope: str  # "project" or "global"
    table: Path  # The table file that holds the row.
    path: Path | None = None  # The URI with the variables expanded.
    problems: list[str] = field(default_factory=list)


def _parse_version(version: str) -> tuple[int, int]:
    numbers = version_numbers(version)
    if numbers is None:
        raise LibraryTableError(f"The KiCad version {version!r} has no major and minor number.")
    return numbers


def _documents_base() -> Path:
    """The documents directory of the user, as KiCad finds it."""
    if sys.platform == "win32":
        # The known folder "Documents" can be moved (for example to OneDrive).
        import ctypes
        from ctypes import wintypes
        from uuid import UUID

        folder_id = UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")
        guid = (ctypes.c_byte * 16).from_buffer_copy(folder_id.bytes_le)
        path_ptr = wintypes.LPWSTR()
        if ctypes.windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(path_ptr)) != 0:
            raise LibraryTableError("Windows does not give the Documents folder.")
        try:
            return Path(path_ptr.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path_ptr)
    if sys.platform == "darwin":
        return Path.home() / "Documents"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _config_base() -> Path:
    """The configuration directory of the user, as KiCad finds it."""
    if sys.platform == "win32":
        if not os.environ.get("APPDATA"):
            raise LibraryTableError("The environment has no APPDATA, thus KiCad has no settings.")
        return Path(os.environ["APPDATA"])
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Preferences"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def kicad_settings_dir(version: str) -> Path:
    """Return the settings directory of a KiCad version (kicad_common.json, the
    global library tables), as PATHS::CalculateUserSettingsPath finds it:
    KICAD_CONFIG_HOME, else the configuration directory of the user and "kicad",
    then "<major>.<minor>" of the version.

    Raises:
        LibraryTableError: The version has no major and minor number, or Windows
            gives no APPDATA.
    """
    major, minor = _parse_version(version)
    config_home = os.environ.get("KICAD_CONFIG_HOME")
    return (Path(config_home) if config_home else _config_base() / "kicad") / f"{major}.{minor}"


def _stock_dir() -> Path | None:
    """The stock library folder of the KiCad installation of the kicad-cli that
    the server uses (find_kicad_cli and stock_library_dir), or None when it is
    not known. The server uses one KiCad installation: the kicad-cli of
    KICAD_CLI or of PATH gives the version, and its installation gives the
    libraries. With an unknown folder (Linux: a second installation), the
    environment or kicad_common.json must set the variables (for example
    KICAD10_SYMBOL_DIR), as in KiCad.
    """
    # kicad_cli imports this module, thus the import is here.
    from .kicad_cli import find_kicad_cli

    return stock_library_dir(find_kicad_cli())


def kicad_stock_dir() -> Path | None:
    """Return the stock library folder of the KiCad installation that the server
    uses (see _stock_dir), or None."""
    return _stock_dir()


def kicad_system_data_dir() -> Path | None:
    """Return the data folder of the KiCad installation that the server uses, in
    the system folders that KiCad searches (kicad_version.system_data_dir), or
    None. Linux and macOS: the stock library folder (_stock_dir)."""
    if sys.platform != "win32":
        return _stock_dir()
    from .kicad_cli import find_kicad_cli  # kicad_cli imports this module

    return system_data_dir(find_kicad_cli())


def kicad_documents_dir(version: str) -> Path:
    """Return the documents folder of a KiCad version (PATHS::getUserDocumentPath):
    KICAD_DOCUMENTS_HOME, else the documents folder of the user, then "KiCad"
    (Windows, macOS) or "kicad" (Linux), then "<major>.<minor>"."""
    major, minor = _parse_version(version)
    folder = "KiCad" if sys.platform in ("win32", "darwin") else "kicad"
    documents_home = os.environ.get("KICAD_DOCUMENTS_HOME")
    base = Path(documents_home) if documents_home else _documents_base()
    return base / folder / f"{major}.{minor}"


def kicad_environment(version: str) -> KicadEnvironment:
    """Return the directories and path variables of a KiCad version.

    Args:
        version: The KiCad version, for example "10.0.6" (kicad-cli version).

    The value of a variable comes from the environment of this process, else
    from ``environment.vars`` of ``kicad_common.json``, else from the default
    of the installation, in this order (COMMON_SETTINGS of KiCad).
    """
    major, minor = _parse_version(version)
    config_dir = kicad_settings_dir(version)

    documents = kicad_documents_dir(version)

    defaults: dict[str, str] = {
        f"KICAD{major}_3RD_PARTY": str(documents / "3rdparty"),
        "KICAD_USER_TEMPLATE_DIR": str(documents / "template"),
    }
    stock = _stock_dir()
    if stock is not None:
        for name, subdir in _STOCK_DIRS.items():
            defaults[f"KICAD{major}_{name}"] = str(stock / subdir)

    settings: dict[str, str] = {}
    common = config_dir / "kicad_common.json"
    if common.is_file():
        values = _json_object(common, "environment", "vars")
        settings = {str(k).strip(): str(v).strip() for k, v in values.items() if v is not None}

    # An environment variable with a value replaces the setting (an empty
    # value does not, InitializeEnvironment of KiCad). KiCad defines each
    # variable of the stock folder, thus a value in the environment applies
    # also when the stock folder is not known.
    variables = {**defaults, **settings}
    stock_names = [f"KICAD{major}_{name}" for name in _STOCK_DIRS]
    for key in set(variables) | set(stock_names):
        if os.environ.get(key):
            variables[key] = os.environ[key]
    return KicadEnvironment(major, minor, config_dir, variables, stock)


def project_variables(project_file: Path) -> dict[str, str]:
    """Return the variables of a project: KIPRJMOD, PROJECTNAME and its text variables.

    Raises:
        LibraryTableError: The project file cannot be read.
    """
    project_file = project_file.absolute()
    variables = {"KIPRJMOD": str(project_file.parent), "PROJECTNAME": project_file.stem}
    if project_file.is_file():
        texts = _json_object(project_file, "text_variables")
        variables.update({k: v for k, v in texts.items() if isinstance(v, str)})
    return variables


def _json_object(path: Path, *keys: str) -> dict:
    """Return the JSON object at the keys of a JSON file, or {} if it has none.
    The file is read as KiCad reads it (read_kicad_json: comments, a byte order
    mark).

    Raises:
        LibraryTableError: The file cannot be read, or a value on the way is
            not a JSON object.
    """
    try:
        value = read_kicad_json(path)
    except OSError as e:
        raise LibraryTableError(f"{path} cannot be read: {e}") from e
    except InputError as e:
        raise LibraryTableError(str(e)) from e
    for key in ("",) + keys:
        if key:
            value = value.get(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            name = ".".join(keys[: keys.index(key) + 1]) if key else "the file"
            raise LibraryTableError(f"{path}: {name} is not a JSON object.")
    return value


def expand(text: str, env: KicadEnvironment, project: dict[str, str] | None = None) -> str:
    """Expand the path variables in a library URI as KiCad does.

    The forms are $NAME, $(NAME), ${NAME} and, on Windows, %NAME%. "\\$"
    (and "\\%" on Windows) is a "$" or "%" with no variable. An unknown
    variable stays as it is. When the result holds brackets, it is expanded
    again, one time for each different text (KIwxExpandEnvVars of KiCad).
    """
    project = project or {}
    seen: set[str] = set()
    while text not in seen:
        seen.add(text)
        text = _expand_once(text, env, project)
        first = min((text.find(c) for c in "{(%" if c in text), default=-1)
        last = max((text.rfind(c) for c in "})%" if c in text), default=-1)
        if first < 0 or last < 0 or first == last:
            break
    return text


def _lookup(name: str, env: KicadEnvironment, project: dict[str, str]) -> str | None:
    # KiCad sets its own variables in its environment, thus they come before
    # the other environment variables. A defined empty variable gives "".
    if name in project:
        return project[name]
    if name in env.variables:
        return env.variables[name]
    if name in os.environ:
        return os.environ[name]
    for pattern, base in _ALIASES:
        if pattern.fullmatch(name):
            return env.variables.get(f"KICAD{env.major}_{base}")
    return None


def _expand_once(text: str, env: KicadEnvironment, project: dict[str, str]) -> str:
    windows = sys.platform == "win32"
    result = []
    i = 0
    while i < len(text):
        char = text[i]
        if (
            char == "\\"
            and i + 1 < len(text)
            and (text[i + 1] == "$" or (windows and text[i + 1] == "%"))
        ):
            result.append(text[i + 1])
            i += 2
            continue
        if char not in "$%" or (char == "%" and not windows):
            result.append(char)
            i += 1
            continue
        if char == "%":
            close, start = "%", i + 1
        elif text[i + 1 : i + 2] in ("(", "{"):
            close, start = ")" if text[i + 1] == "(" else "}", i + 2
        else:
            close, start = "", i + 1
        name = _VARIABLE_CHARS.match(text, start).group()
        end = start + len(name)
        # KiCad also expands a variable with no closing bracket.
        if close and text[end : end + 1] == close:
            end += 1
        value = _lookup(name, env, project) if name else None
        result.append(text[i:end] if value is None else value)
        i = end
    return "".join(result)


def read_table(path: Path, kind: str, kicad: tuple[int, int]) -> list[dict]:
    """Read the rows of one library table file as the installed KiCad reads it.

    KiCad 10.0 and series 11 (the nightly builds 10.99 and the builds 11.0 before the
    release, branch master) read a table with a PEGTL grammar (LIBRARY_TABLE_PARSER, see
    _parse_table). KiCad 8 and 9 keep the reader of this server from before this rule
    (_read_table_before_10).

    Args:
        path: The table file.
        kind: "symbol", "footprint" or "design_block".
        kicad: The major and minor version of the installed KiCad, for example
            (10, 0). (10, 99) is a nightly build of series 11 (branch master).

    Raises:
        LibraryTableError: The file cannot be read, it is not a table of the kind, or
            the server has no rules for the KiCad version.
    """
    # X.99 is a build of series X + 1 (kicad_versions.kicad_series).
    series = kicad[0] + 1 if kicad[1] == 99 else kicad[0]
    if series < 10:
        return _read_table_before_10(path, kind)
    if series > 11:
        raise LibraryTableError(
            f"The server has no rules for the library tables of KiCad {kicad[0]}.{kicad[1]}."
        )
    master = series == 11
    try:
        data = path.read_bytes()
    except OSError as e:
        raise LibraryTableError(f"The library table {path} cannot be read: {e}") from e
    # LIBRARY_TABLE::LIBRARY_TABLE: KiCad 10.0 reads a file of 0 or 1 byte ("1 byte
    # allowed for BOM") as a table with no rows. Master reads only an empty file so.
    if len(data) <= (0 if master else 1):
        return []
    head, rows = _parse_table(data, master, path)
    if head != _TABLE_HEADS[kind]:
        raise LibraryTableError(
            f"The library table {path} is a {head!r} table, not {_TABLE_HEADS[kind]!r}."
        )
    return rows


def _read_table_before_10(path: Path, kind: str) -> list[dict]:
    """The table reader of this server from before the PEGTL rules of KiCad 10: an
    S-expression parse that decodes the escapes. It is not compared with the reader of
    KiCad 8 and 9 (LIB_TABLE::Parse): new work has the rules of KiCad 10 only."""
    try:
        if path.stat().st_size <= 1:
            return []
        root = parse(read_as_kicad(path))
    except (OSError, KiCadEncodingError, SExprError) as e:
        raise LibraryTableError(f"The library table {path} cannot be read: {e}") from e
    if root.head != _TABLE_HEADS[kind]:
        raise LibraryTableError(
            f"The library table {path} is a {root.head!r} table, not {_TABLE_HEADS[kind]!r}."
        )
    rows = []
    for lib in root.children("lib"):
        values = {}
        for key in ("name", "type", "uri", "options", "descr"):
            item = lib.first(key)
            values[key] = item.value(0, "") if item else ""
        values["disabled"] = lib.first("disabled") is not None
        values["hidden"] = lib.first("hidden") is not None
        rows.append(values)
    return rows


# The characters of the PEGTL rules. ``space`` is the ASCII white space of PEGTL
# (tao::pegtl::ascii::space); TOKEN stops only at a parenthesis, a space, a tab, a
# line feed and a carriage return.
_PEG_SPACE = b" \t\n\r\v\f"
_TOKEN_STOP = b"() \t\n\r"
_TABLE_KEYWORDS = (b"sym_lib_table", b"fp_lib_table", b"design_block_lib_table")
# The properties of a row (LIB_PROPERTY_KEY), with the key of the row dict.
_ROW_KEYS = {b"name": "name", b"type": "type", b"uri": "uri", b"options": "options",
             b"descr": "descr"}  # fmt: skip
# The escapes of the QUOTED_TEXT action of master (library_table_parser.cpp).
_MASTER_ESCAPES = {ord("n"): b"\n", ord("r"): b"\r", ord("\\"): b"\\", ord('"'): b'"'}


def parse_raw_table(data: bytes, path: Path) -> tuple[str, list[dict]]:
    """Parse a table with the rules of KiCad 10.0 (_parse_table), and keep each value
    as its bytes: a tool that writes the table again gives each row the same bytes,
    thus KiCad 10.0 reads the same values.

    Raises:
        LibraryTableError: KiCad 10.0 cannot read the table.
    """
    return _parse_table(data, False, path, decode=False)


def _parse_table(
    data: bytes, escapes: bool, path: Path, decode: bool = True
) -> tuple[str, list[dict]]:
    """Parse a table as LIBRARY_TABLE_PARSER of KiCad 10 does: the rules of
    LIBRARY_TABLE_GRAMMAR (``include/libraries/library_table_grammar.h``, tag 10.0.6)
    and the actions of ``common/libraries/library_table_parser.cpp``.

    - The file must start with "(" and the table keyword, with no space between
      them. ``(version N)`` is optional. Each row is ``(lib`` and one or more
      members: a property ``(name V)``, ``(type V)``, ``(uri V)``, ``(options V)``,
      ``(descr V)``, or the markers ``(hidden)`` and ``(disabled)``. A property has
      no space after "(" and before ")". Each other text is an error.
    - A value is a quoted text or a token. KiCad 10.0 takes the text between the
      quotes with no change, and the first '"' ends it. Master (``escapes``) reads
      the escapes ``\\n``, ``\\r``, ``\\\\`` and ``\\"`` (``ESCAPE``); an other escape stays
      as it is.
    - A property that comes more than one time gets its last value. A missing
      property is empty.
    - A value that is not valid UTF-8 becomes empty (``wxString::FromUTF8`` in
      ``LIBRARY_TABLE::addRowFromIR``).

    Returns:
        The table keyword and the rows.

    Raises:
        LibraryTableError: The grammar does not accept the file. The message has the
            text of LIBRARY_TABLE_PARSER::Parse.
    """
    size = len(data)
    pos = 0

    def kicad_error(message: str) -> LibraryTableError:
        return LibraryTableError(
            f"The library table {path} cannot be read: KiCad gives {message!r}."
        )

    def syntax_error(at: int) -> LibraryTableError:
        # parse_error of an if_must rule: the position where the rule failed.
        line = data.count(b"\n", 0, at) + 1
        column = at - (data.rfind(b"\n", 0, at) + 1) + 1
        return kicad_error(f"Syntax error at line {line}, column {column}")

    def no_parse() -> LibraryTableError:
        # parse() gives false: the rule that failed has no if_must.
        return kicad_error("An unexpected error occurred while reading library table")

    def spaces(at: int) -> int:
        while at < size and data[at] in _PEG_SPACE:
            at += 1
        return at

    def value(at: int) -> tuple[bytes, int] | None:
        """PROPERTY_VALUE: QUOTED_TEXT or TOKEN."""
        if at < size and data[at] == ord('"'):
            end = at + 1
            while True:
                if end >= size:
                    # if_must: the closing quote must come.
                    raise syntax_error(at + 1)
                if data[end] == ord('"'):
                    break
                end += 2 if escapes and data[end] == ord("\\") and end + 1 < size else 1
            inner = data[at + 1 : end]
            return (_unescape(inner) if escapes else inner), end + 1
        end = at
        while end < size and data[end] not in _TOKEN_STOP:
            end += 1
        return (data[at:end], end) if end > at else None

    def keyword_value(at: int, keywords: tuple[bytes, ...]) -> tuple[bytes, bytes, int] | None:
        """seq< LPAREN, keyword, plus< space >, PROPERTY_VALUE, RPAREN >."""
        if at >= size or data[at] != ord("("):
            return None
        key = next((k for k in keywords if data.startswith(k, at + 1)), None)
        if key is None:
            return None
        after = at + 1 + len(key)
        start = spaces(after)
        if start == after:
            return None
        found = value(start)
        if found is None:
            return None
        text, end = found
        if end >= size or data[end] != ord(")"):
            return None
        return key, text, end + 1

    if not data.startswith(b"("):
        raise no_parse()
    head = next((k for k in _TABLE_KEYWORDS if data.startswith(k, 1)), None)
    if head is None:
        raise syntax_error(1)
    pos = 1 + len(head)
    # pad_opt< TABLE_VERSION, space >
    pos = spaces(pos)
    version = keyword_value(pos, (b"version",))
    if version is not None:
        pos = spaces(version[2])
    rows: list[dict] = []
    # star< pad< LIB_ROW, space > >
    while True:
        start = spaces(pos)
        if start >= size or data[start] != ord("("):
            break
        # LIB_ROW: if_must< pad< LPAREN, space >, "lib", plus< space >,
        # plus< pad< LIB_ROW_MEMBER, space > >, pad< RPAREN, space > >
        at = spaces(start + 1)
        if not data.startswith(b"lib", at):
            raise syntax_error(at)
        at += 3
        if spaces(at) == at:
            raise syntax_error(at)
        at = spaces(at)
        row: dict = dict.fromkeys(_ROW_KEYS.values(), "" if decode else b"")
        row["disabled"] = row["hidden"] = False
        members = 0
        while True:
            member = keyword_value(at, tuple(_ROW_KEYS))
            if member is not None:
                row[_ROW_KEYS[member[0]]] = _from_utf8(member[1]) if decode else member[1]
                at = member[2]
            elif data.startswith(b"(hidden)", at):
                row["hidden"] = True
                at += len(b"(hidden)")
            elif data.startswith(b"(disabled)", at):
                row["disabled"] = True
                at += len(b"(disabled)")
            else:
                break
            members += 1
            at = spaces(at)
        if members == 0:
            raise syntax_error(at)
        if at >= size or data[at] != ord(")"):
            raise syntax_error(at)
        pos = spaces(at + 1)
        rows.append(row)
    # pad< RPAREN, space >, then eof
    if pos >= size or data[pos] != ord(")"):
        raise syntax_error(pos)
    if spaces(pos + 1) != size:
        raise no_parse()
    return head.decode(), rows


def _unescape(inner: bytes) -> bytes:
    """The QUOTED_TEXT action of master: a backslash and the next byte."""
    out = bytearray()
    index = 0
    while index < len(inner):
        byte = inner[index]
        if byte != ord("\\") or index + 1 == len(inner):
            out.append(byte)
        else:
            index += 1
            out += _MASTER_ESCAPES.get(inner[index], b"\\" + bytes([inner[index]]))
        index += 1
    return bytes(out)


def _from_utf8(value: bytes) -> str:
    """wxString::FromUTF8: an empty string when the bytes are not valid UTF-8."""
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def library_rows(
    kind: str, version: str, project_file: Path | None = None
) -> tuple[list[LibraryRow], list[str]]:
    """Return the libraries of the global table and of the project table.

    Args:
        kind: "symbol", "footprint" or "design_block".
        version: The KiCad version, for example "10.0.6".
        project_file: The .kicad_pro file, or None for the global table only.

    Returns:
        (rows, problems). The rows are in the sequence in which KiCad reads
        them: the global table, then the project table. The rows of a nested
        table replace its "Table" row. A disabled nested table gives no rows,
        and a hidden one makes its rows hidden. ``problems`` names the tables
        that cannot be read.

    Raises:
        LibraryTableError: The version or kicad_common.json cannot be read.
    """
    env = kicad_environment(version)
    project = project_variables(project_file) if project_file else {}
    rows: list[LibraryRow] = []
    problems: list[str] = []
    tables = [("global", env.config_dir / TABLE_FILES[kind])]
    if project_file:
        tables.append(("project", project_file.parent / TABLE_FILES[kind]))
    for scope, table in tables:
        if not table.is_file():
            if scope == "global":
                problems.append(f"The global library table {table} does not exist.")
            continue
        _add_rows(kind, scope, table, False, env, project, rows, problems, set())
    if env.stock_dir is None and any(
        row.path is None and _uses_stock_variable(row.uri, env) for row in rows
    ):
        problems.append(_unknown_stock_problem(env))
    return rows, problems


def _uses_stock_variable(uri: str, env: KicadEnvironment) -> bool:
    """True when the URI has a variable of the stock library folder of the KiCad
    version (KICAD<major>_SYMBOL_DIR and the others), or an alias that gets the
    value of one of them (_ALIASES)."""
    names = {f"KICAD{env.major}_{name}" for name in _STOCK_DIRS}
    for match in _URI_VARIABLE.finditer(uri):
        name = next(group for group in match.groups() if group)
        if name in names:
            return True
        if any(pattern.fullmatch(name) and base in _STOCK_DIRS for pattern, base in _ALIASES):
            return True
    return False


def _unknown_stock_problem(env: KicadEnvironment) -> str:
    """The problem of a stock library folder that the server does not know: why,
    and what to set."""
    # kicad_cli imports this module, thus the import is here.
    from .kicad_cli import find_kicad_cli

    text = (
        "The server does not know the stock library folder of the KiCad installation of "
        f"the kicad-cli {find_kicad_cli()} (KICAD_CLI or PATH), thus its path variables "
        f"(for example KICAD{env.major}_SYMBOL_DIR) have no value."
    )
    if sys.platform == "win32":
        override = os.environ.get("KICAD_STOCK_DATA_HOME")
        if override:
            text += f" The folder of KICAD_STOCK_DATA_HOME does not exist: {override}."
        else:
            text += (
                " The folder share\\kicad above the folder of kicad-cli does not exist: set "
                "KICAD_CLI to kicad-cli.exe in the folder bin of the KiCad installation."
            )
    elif sys.platform == "darwin":
        text += (
            " The application bundle of kicad-cli has no folder Contents/SharedSupport: set "
            "KICAD_CLI to kicad-cli in KiCad.app/Contents/MacOS."
        )
    else:
        text += " On Linux the build of KiCad sets this folder, and kicad-cli does not give it."
    return text + (
        " Or set the variables in the environment of the server or in kicad_common.json "
        '(docs/installation.md, "More than one KiCad").'
    )


def _add_rows(kind, scope, table, hidden, env, project, rows, problems, seen) -> None:
    try:
        real = table.resolve()
    except OSError:
        real = table
    if real in seen:
        # KiCad loads each table one time (LIBRARY_MANAGER).
        problems.append(f"A reference to the library table {table} already exists.")
        return
    seen.add(real)
    try:
        values = read_table(table, kind, (env.major, env.minor))
    except LibraryTableError as e:
        problems.append(str(e))
        return
    for value in values:
        expanded = expand(value["uri"], env, project)
        if value["type"] == NESTED_TABLE:
            if value["disabled"]:
                continue
            # A nested table can be relative to the table that holds it.
            child = Path(expanded)
            if not child.is_absolute():
                child = table.parent / child
            _add_rows(
                kind, scope, child, hidden or value["hidden"], env, project, rows, problems, seen
            )
            continue
        row = LibraryRow(
            name=value["name"],
            type=value["type"],
            uri=value["uri"],
            options=value["options"],
            description=value["descr"],
            disabled=value["disabled"],
            hidden=hidden or value["hidden"],
            scope=scope,
            table=table,
        )
        if re.search(r"\$[({]", expanded):
            row.problems.append(f"The URI has a variable with no value: {expanded}")
        elif Path(expanded).is_absolute():
            row.path = Path(expanded)
        else:
            # KiCad makes such a path absolute from its working directory.
            row.problems.append(f"The URI is a relative path: {expanded}")
        rows.append(row)


def active_rows(rows: list[LibraryRow]) -> list[LibraryRow]:
    """Return the row that KiCad uses for each library name.

    A later row replaces an earlier row with the same name, also when the later
    row is disabled or hidden. The row stays at the place of the first row with
    its name (``LIBRARY_MANAGER::Rows`` of KiCad 10).
    """
    # A dict keeps the place of the first key when a later value replaces it.
    active: dict[str, LibraryRow] = {}
    for row in rows:
        active[row.name] = row
    return list(active.values())


def find_library(
    kind: str,
    name: str,
    version: str,
    project_file: Path | None = None,
    rows: tuple[list[LibraryRow], list[str]] | None = None,
) -> tuple[LibraryRow | None, list[str]]:
    """Return the row that KiCad uses for the library name, and the table problems.

    The row can be disabled: then KiCad does not load the library. KiCad uses
    no row of a table that it cannot read (``LIBRARY_TABLE`` of KiCad 10 is
    then not OK), thus the row is the same as in KiCad. KiCad shows the
    problems to the user.

    Args:
        rows: The result of library_rows for the same kind, version and
            project, to find more than one library with one read of the tables.

    Returns:
        (row or None, problems of library_rows).

    Raises:
        LibraryTableError: The version or kicad_common.json cannot be read.
    """
    rows, problems = rows if rows is not None else library_rows(kind, version, project_file)
    for row in active_rows(rows):
        if row.name == name:
            return row, problems
    return None, problems

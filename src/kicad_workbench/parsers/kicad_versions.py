"""File versions of the KiCad releases, the KiCad series with known rules, and the
files that this server reads and changes.

A file is read as the installed KiCad loads it: the format follows the file version
(its (version N)) only where the parser of that KiCad branches on it. This server
reads and changes the files of KiCad 8 and later, of each build of a known series
(kicad_series). KiCad does not open a file of a newer version.

The file versions are dates (SEXPR_SCHEMATIC_FILE_VERSION,
SEXPR_SYMBOL_LIB_FILE_VERSION and SEXPR_BOARD_FILE_VERSION in the KiCad
source). All file formats use the same time line.
"""

import re
from dataclasses import dataclass

from ..errors import KicadFileError
from .sexpr import Atom, Node, file_header, property_field
from .sub_symbols import sub_symbols


@dataclass(frozen=True)
class Release:
    """The file versions that one KiCad release writes (each build of its series).

    released is False for a series before its first release: its nightly builds
    (X.99 of the series before) and its release candidates have the rules and the file
    versions of branch master of the KiCad source, of the date of the entry.
    """

    name: str
    schematic: int
    symbol_library: int
    board: int
    released: bool = True
    # The version of a footprint library file when it is not the board version: series
    # 11 has SEXPR_FOOTPRINT_LIB_FILE_VERSION (pcb_io_kicad_sexpr.h of branch master).
    footprint_library: int = 0

    @property
    def series(self) -> int:
        """The series of the release: its major version."""
        return int(self.name.split(".")[0])

    @property
    def footprint(self) -> int:
        """The version of a footprint file (.kicad_mod) that the release writes: the
        board version (KiCad 8 to 10), or footprint_library."""
        return self.footprint_library or self.board

    @property
    def title(self) -> str:
        """The release in a text for the user: "KiCad 10.0", or for a series before its
        release "KiCad 11 (a nightly build 10.99 or a release candidate 11.0.0-rcN)"."""
        if self.released:
            return f"KiCad {self.name}"
        return (
            f"KiCad {self.series} (a nightly build {self.series - 1}.99 or a release "
            f"candidate {self.name}.0-rcN)"
        )

    @property
    def builds(self) -> str:
        """The builds of the series, for a list of the known versions: "10.0.x", or
        "11 (10.99.x, 11.0.x)" for a series before its release."""
        if self.released:
            return f"{self.name}.x"
        return f"{self.series} ({self.series - 1}.99.x, {self.name}.x)"


RELEASES = (
    Release("8.0", 20231120, 20231120, 20240108),
    Release("9.0", 20250114, 20241209, 20241229),
    Release("10.0", 20260306, 20251024, 20260206),
    # Series 11 before its release: SEXPR_SCHEMATIC_FILE_VERSION and
    # SEXPR_SYMBOL_LIB_FILE_VERSION (eeschema/sch_file_versions.h) and
    # SEXPR_BOARD_FILE_VERSION (pcb_io_kicad_sexpr.h) of branch master, 84c039eba9
    # (2026-11-28).
    # SEXPR_FOOTPRINT_LIB_FILE_VERSION 20261031 (a footprint library file with the
    # header kicad_footprint_lib, FOOTPRINT_LIB_HEAD).
    Release("11.0", 20261123, 20261123, 20261031, released=False, footprint_library=20261031),
)
KICAD8, KICAD9, KICAD10, KICAD11 = RELEASES
# The nightly builds of the next series: X.99 is a build of series X + 1 (user
# decisions 2026-11-28 and 2026-11-29, plans/roadmap.md "Decisions", "KiCad series").
# Today 10.99.x, the nightly builds of KiCad 11 (branch master).
NIGHTLY = (10, 99)
# A release candidate of the first release of a series: "<major>.0.0-rcN" (the tags
# 10.0.0-rc1 and 10.0.0-rc2 of KiCad; KICAD_SEMANTIC_VERSION of
# cmake/KiCadVersion.cmake). It is a build before the release of its series: the tags
# 10.0.0-rc1 and 10.0.0-rc2 write the schematic version 20260101, the tag 10.0.0 writes
# 20260306. A release candidate of a later patch release (10.0.1-rc1) writes the file
# versions of the release.
_FIRST_RELEASE_CANDIDATE = re.compile(r"\s*(\d+)\.0\.0-rc\d", re.IGNORECASE)
# In a file before this version, "~" is an empty field value, pin name or pin
# number (parseProperty and parseSymbolPin of KiCad 10).
EMPTY_TEXT_MARKER = 20250318
# From this version, a schematic has variants: (variant ...) in the instances of
# a symbol (SEXPR_SCHEMATIC_FILE_VERSION 20250922, sch_file_versions.h).
SCHEMATIC_VARIANTS = 20250922
# From this version, (in_bom ...) of a variant has the positive logic; before it, the
# parser inverts it (parseSchematicSymbol of KiCad 10.0.6, SEXPR_SCHEMATIC_FILE_VERSION
# 20260306).
SCHEMATIC_VARIANT_IN_BOM = 20260306
# From this version, KiCad writes hide, show_name and do_not_autoplace of a field
# in the property; before it, the hidden state is in the effects
# (SEXPR_SCHEMATIC_FILE_VERSION 20251028, "Updated properties formatting").
SCHEMATIC_FIELD_FLAGS = 20251028
# From this version, a symbol declares its body styles with (body_styles ...).
# Before it, KiCad finds the body styles from the drawings (parseLibSymbol).
DECLARED_BODY_STYLES = 20250827


def version_numbers(version: str) -> tuple[int, int] | None:
    """Return (major, minor) of a KiCad version, for example "10.0.6" (kicad-cli
    version), or None when the text has no major and minor number."""
    match = re.match(r"\s*(\d+)\.(\d+)", version)
    return (int(match.group(1)), int(match.group(2))) if match else None


def version_triple(version: str) -> tuple[int, int, int] | None:
    """Return (major, minor, patch) of a KiCad version, for example "10.0.6", or None."""
    match = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", version)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def is_first_release_candidate(version: str) -> bool:
    """True for a release candidate of the first release of a series, for example
    "11.0.0-rc1" (_FIRST_RELEASE_CANDIDATE)."""
    return _FIRST_RELEASE_CANDIDATE.match(version) is not None


def is_nightly(version: str) -> bool:
    """True for a nightly build (X.99.x, a build of series X + 1), for example
    "10.99.0-7054-gb039616b8d"."""
    numbers = version_numbers(version)
    return numbers is not None and numbers[1] == 99


def kicad_series(version: str) -> int | None:
    """Return the series (the major version of KiCad) of a build, or None when the
    server does not know the series or the build.

    A series is one major version, and X.99 is series X + 1 (user decisions 2026-11-28
    and 2026-11-29): series 10 is each build 10.0.x (each patch release, a release
    candidate of a patch release, a development build of the branch); series 11 is each
    nightly build 10.99.x, each release candidate 11.0.0-rcN and each build 11.0.x. The
    server uses the rules of the series of the build, and it does not tell one build of
    a series from an other except by the rules "from build X".

    A build before the release of a released series (a nightly build 9.99.x, a release
    candidate of the first release, 10.0.0-rc1) has other file versions (the tags
    10.0.0-rc1 and 10.0.0-rc2 write the schematic version 20260101, the tag 10.0.0
    writes 20260306): the server has no rules for it. Before the release of a series
    (Release.released), its nightly builds and release candidates have the rules of the
    series (branch master).
    """
    release = kicad_release(version)
    return release.series if release is not None else None


def kicad_release(version: str) -> Release | None:
    """Return the release (the series entry of RELEASES) of an installed KiCad version,
    for example KICAD10 for "10.0.6" and KICAD11 for "10.99.0-7054-gb039616b8d".

    Returns:
        The release, or None for a version of a series that is not in RELEASES, a
        version that is not X.0.x or X.99.x, and a build before the release of a
        released series (kicad_series).
    """
    numbers = version_numbers(version)
    if numbers is None or numbers[1] not in (0, 99):
        return None
    series = numbers[0] + 1 if numbers[1] == 99 else numbers[0]
    release = next((release for release in RELEASES if release.series == series), None)
    before = numbers[1] == 99 or is_first_release_candidate(version)
    if release is not None and release.released and before:
        return None
    return release


def _version_text(text: str | None) -> int | None:
    return int(text) if text and text.isascii() and text.isdigit() else None


def file_version(root: Node) -> int | None:
    """Return the (version N) of a parsed KiCad file, or None.

    KiCad reads the version only as the first item after the head
    (parseHeader). Else it uses the version of its own build.
    """
    items = root.items[1:]
    first = items[0] if items else None
    if not isinstance(first, Node) or first.head != "version":
        return None
    return _version_text(first.value(0))


# The head of a footprint file of series 11: (kicad_footprint_lib (version N)
# (generator ...) (generator_version ...) (footprint ...)) (FormatFootprintLibFile of
# branch master, commits 68825c1a84, 6d1bda0b04 and 52c5b9a66c).
FOOTPRINT_LIB_HEAD = "kicad_footprint_lib"


def _inner_versions(footprint: Node) -> list[int]:
    return [
        n for n in (_version_text(node.value(0)) for node in footprint.children("version")) if n
    ]


def library_footprint(root: Node) -> Node | None:
    """Return the footprint of a parsed .kicad_mod file as a footprint library of KiCad
    loads it, or None.

    - (footprint ...) or (module ...): the file is the footprint (KiCad 8 to 10; branch
      master reads these files too, ParseFootprintLib).
    - (kicad_footprint_lib ...) of series 11: FP_CACHE::Load of branch master keeps the
      first footprint by name (the footprints of the file are in a map by name).
    """
    if root.head in ("footprint", "module"):
        return root
    if root.head == FOOTPRINT_LIB_HEAD:
        footprints = root.children("footprint")
        return min(footprints, key=lambda node: node.value(0, "")) if footprints else None
    return None


def footprint_version(root: Node) -> int | None:
    """Return the file version of a parsed footprint (a .kicad_mod file), or None.

    PCB_IO_KICAD_SEXPR_PARSER::parseFOOTPRINT_unchecked reads each (version N) of the
    footprint, also after its name, and keeps the largest (m_requiredVersion). A file
    of series 11 (FOOTPRINT_LIB_HEAD) has the version in the header, before the first
    footprint (ParseFootprintLib of branch master: else KiCad does not load the file);
    the version of the footprint is the largest of the header and of its own versions.
    """
    if root.head in ("footprint", "module"):
        numbers = _inner_versions(root)
        return max(numbers) if numbers else None
    if root.head != FOOTPRINT_LIB_HEAD:
        return None
    items = [item for item in root.items[1:] if isinstance(item, Node)]
    first = items[0] if items else None
    header = (
        _version_text(first.value(0)) if first is not None and first.head == "version" else None
    )
    footprint = library_footprint(root)
    if header is None or footprint is None:
        return None
    return max([header, *_inner_versions(footprint)])


def header_version(text: str, head: str) -> int | None:
    """Return the (version N) of the text of a KiCad file with the head, or None.

    Only the header is read (sexpr.file_header), thus a large file needs no
    parse.
    """
    header = file_header(text)
    return _version_text(header[1]) if header and header[0] == head else None


def check_schematic_version(version: int | None) -> int:
    """Return the version of a schematic if this server can read and change it.

    Raises:
        KicadFileError: The file has no version, or a version older than KiCad 8.0.

    A newer file than the installed KiCad is an error before each tool
    (utils/file_versions): that check knows the installed KiCad. A nightly build of
    series 11 writes the versions of branch master, and each new build can add a
    version: the server reads them with the newest rules of the series.
    """
    if version is None:
        raise KicadFileError("The schematic has no file version, (version N).")
    if version < KICAD8.schematic:
        raise KicadFileError(
            f"The schematic has the file version {version}, which is older than the "
            f"version of KiCad 8.0 ({KICAD8.schematic}). This server reads and changes "
            "the files of KiCad 8 and later. Open the file in KiCad 8 or later and save it."
        )
    return version


def check_board_version(version: int | None) -> int:
    """Return the version of a board if the text reader of this server reads it:
    the board version of the releases KiCad 8, 9 and 10 (the text reader has no
    rules of a nightly build).

    Raises:
        KicadFileError: The board has no version, or not the version of KiCad 8.0,
            9.0 or 10.0.
    """
    if version is None:
        raise KicadFileError("The board has no file version, (version N).")
    if version < KICAD8.board:
        raise KicadFileError(
            f"The board has the file version {version}, which is older than the version of "
            f"KiCad 8.0 ({KICAD8.board}). Open the board in KiCad 8 or later and save it."
        )
    if version > KICAD10.board:
        raise KicadFileError(
            f"The board has the file version {version}, which is newer than the version of "
            f"KiCad 10.0 ({KICAD10.board}). The text reader of this server has no rules for "
            "it: use a Python with pcbnew of that KiCad."
        )
    if version not in {release.board for release in RELEASES}:
        raise KicadFileError(
            f"The board has the file version {version} of a nightly build, not of a release "
            "of KiCad 8, 9 or 10. The text reader of this server has no rules for it: use a "
            "Python with pcbnew of that KiCad, or save the board in a release."
        )
    return version


def schematic_version(root: Node) -> int:
    """Return the version of a parsed schematic (see check_schematic_version)."""
    return check_schematic_version(file_version(root))


def schematic_text_version(text: str) -> int:
    """Return the version of the text of a schematic (see check_schematic_version)."""
    return check_schematic_version(header_version(text, "kicad_sch"))


def file_text(text: str, version: int | None) -> str:
    """Return a field value, a pin name or a pin number of a file as KiCad reads it.

    "~" of a file before EMPTY_TEXT_MARKER is an empty text: the parser of KiCad
    10 reads it as empty (parseSchField, parseProperty, parseSymbolPin). KiCad 8
    and 9 keep "~" of a pin, but GetShownName and GetShownNumber give an empty
    text (the netlist uses them). The caller decides where KiCad 8 and 9 keep "~"
    (for example the (pin "N") that KiCad writes with GetNumber).

    Args:
        version: The file version, or None when it is not known (the text stays).
    """
    if text == "~" and version is not None and version < EMPTY_TEXT_MARKER:
        return ""
    return text


def is_release_schematic(version: int) -> bool:
    """Return True if a release writes this schematic version, False for a nightly build."""
    return any(release.schematic == version for release in RELEASES)


def release_of_schematic(version: int) -> Release:
    """Return the newest release whose schematic version is not newer than a version.

    A file of a nightly build gets the release before the build. Each build of
    that nightly series reads the files of this release.
    """
    return [release for release in RELEASES if release.schematic <= version][-1]


def release_of_symbol_library(version: int) -> Release:
    """Return the oldest release that writes a symbol library version or a newer one,
    or the newest release for a newer version."""
    for release in RELEASES:
        if version <= release.symbol_library:
            return release
    return RELEASES[-1]


def _has_empty_text_marker(symbol: Node) -> bool:
    """Return True if a field value, a pin name or a pin number is "~"."""
    for prop in symbol.walk("property"):
        field = property_field(prop)
        if field is not None and field[1] == "~":
            return True
    for pin in symbol.walk("pin"):
        for head in ("name", "number"):
            node = pin.first(head)
            if node is not None and node.value(0) == "~":
                return True
    return False


def _has_alternate_body_style(symbol: Node) -> bool:
    """Return True if a sub-symbol "<name>_<unit>_<style>" has a style after 1.

    Raises:
        KicadParseError: KiCad cannot read the name of a sub-symbol.
    """
    return any(style > 1 for _unit, style, _sub in sub_symbols(symbol))


def _has_bold_stroke_text(symbol: Node) -> bool:
    """Return True if a text is bold, has a line width and uses the stroke font.

    EDA_TEXT::MigrateLegacyBoldStrokeWidth changes only such a text.
    """
    for font in symbol.walk("font"):
        bold = font.first("bold")
        thickness = font.first("thickness")
        if bold is None or bold.value(0, "yes") != "yes" or font.first("face") is not None:
            continue
        if thickness is None:
            continue
        try:
            width = float(thickness.value(0, "0"))
        except ValueError:
            # Not a number: the result of the conversion is not known.
            return True
        if width > 0.000001:
            return True
    return False


def _has_bare_bar(symbol: Node) -> bool:
    """Return True if a bare token holds "|"."""
    return any(
        not item.quoted and "|" in item.text
        for node in symbol.walk()
        for item in node.items
        if isinstance(item, Atom)
    )


# The parser of KiCad reads a symbol (parseLibSymbol, parseProperty,
# parseSymbolPin, parseEDA_TEXT) with conversions for files before these
# versions (branch master, 2026-11-02). A symbol of a library is in the file
# format of the library. In a schematic, KiCad reads it with the version of the
# schematic. Thus a conversion between the two versions must not apply to the
# symbol. Each item: the version, the test for the symbol, the conversion.
_SYMBOL_CONVERSIONS = (
    (
        EMPTY_TEXT_MARKER,
        _has_empty_text_marker,
        'the text "~" of a field or a pin is an empty text',
    ),
    (
        DECLARED_BODY_STYLES,
        _has_alternate_body_style,
        "the body styles of a symbol come from its drawings",
    ),
    (20260826, _has_bold_stroke_text, "the line width of bold text has the old meaning"),
)
# The lexer reads "|" as a token (SetKnowsBar) in a symbol library from this
# version, and in a schematic from the second version.
_BAR_LIBRARY = 20240529
_BAR_SCHEMATIC = 20240620


def library_version_problem(library: int | None, schematic: int) -> str | None:
    """Return why the file version of a symbol library does not fit a schematic, or None.

    Args:
        library: The file version of the symbol library, or None.
        schematic: The file version of the schematic.
    """
    if library is None:
        return "The symbol library has no file version, (version N)."
    if library < KICAD8.symbol_library:
        return (
            f"The symbol library has the file version {library}, which is older than "
            f"the version of KiCad 8.0 ({KICAD8.symbol_library})."
        )
    if library > schematic:
        return (
            f"The symbol library has the file version {library}, which is newer than "
            f"the schematic ({schematic}). The KiCad version of the schematic cannot "
            "read the symbol."
        )
    return None


def symbol_library_problem(symbol: Node, library: int | None, schematic: int) -> str | None:
    """Return why a symbol of a library cannot go into a schematic, or None.

    The symbol is the text that goes into the schematic: KiCad reads it there with the
    version of the schematic (library_version_problem, then the conversions).

    Args:
        symbol: The (symbol ...) of the library.
        library: The file version of the symbol library, or None.
        schematic: The file version of the schematic.

    Raises:
        KicadParseError: KiCad cannot read the name of a sub-symbol.
        LocaleNumberError: A number of such a name depends on the locale of KiCad.
    """
    problem = library_version_problem(library, schematic)
    if problem is not None:
        return problem
    reasons = [
        f"for a file version before {version}, {meaning}"
        for version, applies, meaning in _SYMBOL_CONVERSIONS
        if library < version <= schematic and applies(symbol)
    ]
    if (library >= _BAR_LIBRARY) != (schematic >= _BAR_SCHEMATIC) and _has_bare_bar(symbol):
        reasons.append('the character "|" in a bare token ends the token only in one file')
    if not reasons:
        return None
    return (
        f"The symbol library has the file version {library} and the schematic has "
        f"the file version {schematic}. KiCad reads the symbol in the schematic in a "
        f"different way: {'; '.join(reasons)}."
    )

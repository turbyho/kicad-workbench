"""The STEP file of a board and the PDF file of a schematic, made by KiCad.

Traps of the 3D export of KiCad 11:

- When KiCad does not find the file of a 3D model, it leaves out the component, and its answer is a
  success with no message. Thus the STEP file is compared with the footprints: it has the reference
  of each component at its models.
- "use_pcb_center_origin" has no effect: the zero point is then the corner of the page. An own zero
  point has the correct effect.
"""

import re
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_edit import to_nm
from .board_shape import read_shape
from .new_board import Outline
from .schematic_reader import natural_key
from .session import KicadError
from .variants import check_variant


@dataclass(frozen=True)
class StepFile:
    """The STEP file, and the components that it does not have.

    Args:
        data: The content of the file.
        origin: The zero point in mm, as a place on the board of KiCad.
        outline: The box of the board, or nothing when the tool cannot read the outline.
        components: The number of the components with all their 3D models.
        missing: The references of the components for each model that KiCad did not find.
        no_model: The components whose footprint has no 3D model, with their values.
        dnp: The components that are not there because of DNP.
    """

    data: bytes
    origin: tuple[float, float]
    outline: Outline | None
    components: int
    missing: dict[str, list[str]]
    no_model: list[str]
    dnp: list[str]


def make_step(
    board: Any, name: str, variant: str, origin: tuple[float, float] | None, include_dnp: bool
) -> StepFile:
    """Let KiCad make the STEP file of an open board. No origin: the lower left corner of the board.

    Raises:
        InputError: The board has no such variant, or no outline that gives the zero point.
        KicadError: KiCad did not make the file.
    """
    check_variant(board, variant)
    outline = None
    try:
        outline = read_shape(board).outline.box()
    except InputError as error:
        if origin is None:
            raise InputError(f"{error} Give origin, the zero point of the file.") from error
    if origin is None:
        origin = outline.left, outline.top + outline.height
    data = _export_step(board, name, variant, origin, include_dnp)
    found = references_in(data)
    complete = 0
    missing: dict[str, list[str]] = {}
    no_model, dnp = [], []
    shown: list[tuple[str, list[str]]] = []
    for item in sorted(board.get_footprints(), key=_reference_key):
        reference = item.reference_field.text.value
        models = [model.filename for model in item.definition.models if model.visible]
        if not models:
            value = item.value_field.text.value
            no_model.append(f"{reference} ({value})" if value else reference)
        elif not include_dnp and is_dnp(item, variant):
            dnp.append(reference)
        else:
            shown.append((reference, models))
    # Footprints can have one reference ("REF**"): the file must have the models of all of them.
    expected = Counter(reference for reference, models in shown for _ in models)
    for reference, models in shown:
        if found[reference] >= expected[reference]:
            complete += 1
        else:
            for model in models:
                missing.setdefault(model, []).append(reference)
    return StepFile(data, origin, outline, complete, missing, no_model, dnp)


def _reference_key(footprint: Any) -> Any:
    return natural_key(footprint.reference_field.text.value)


def is_dnp(footprint: Any, variant: str) -> bool:
    """If a variant does not populate a footprint. A variant with no record is the default one."""
    for record in footprint.variants:
        if record.name == variant:
            return record.proto.do_not_populate
    return footprint.attributes.do_not_populate


def without_body(board: Any) -> tuple[list[str], list[str]]:
    """The components of the default variant that a 3D picture does not show: the ones with DNP, and
    the ones whose footprint has no 3D model."""
    dnp, no_model = [], []
    for item in sorted(board.get_footprints(), key=_reference_key):
        if not any(model.visible for model in item.definition.models):
            no_model.append(item.reference_field.text.value)
        elif is_dnp(item, ""):
            dnp.append(item.reference_field.text.value)
    return dnp, no_model


def references_in(data: bytes) -> Counter[str]:
    """The references in a STEP file, with the number of the models of each one."""
    names = re.findall(rb"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('[^']*','([^']*)'", data)
    return Counter(name.decode("utf-8", "replace") for name in names)


def _export_step(
    board: Any, name: str, variant: str, origin: tuple[float, float], include_dnp: bool
) -> bytes:
    from kipy.board_jobs import Export3DSettings
    from kipy.proto.board.board_jobs_pb2 import B3D_STEP

    settings = Export3DSettings()
    job = settings.proto
    job.format = B3D_STEP
    job.variant = variant
    job.has_user_origin = True
    job.origin.x_nm, job.origin.y_nm = (to_nm(value) for value in origin)
    job.include_unspecified = True
    job.include_dnp = include_dnp
    job.substitute_models = True  # A STEP file with the name of a VRML model.
    job.export_board_body = True
    job.export_components = True
    job.optimize_step = True
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder).resolve() / f"{name}.step"  # The CAD shows the name of the file.
        result = board.export_3d(str(file), settings)
        return _content(file, result, "STEP")


def make_pdf(schematic: Any, variant: str, black_and_white: bool) -> tuple[bytes, int]:
    """Let KiCad make the PDF file of an open schematic, and give it with the number of its pages.

    Raises:
        InputError: The schematic has no such variant.
        KicadError: KiCad did not make the file.
    """
    from kipy.proto.schematic.schematic_jobs_pb2 import SJPS_AUTO
    from kipy.schematic_jobs import PlotSettings

    check_variant(schematic, variant)
    settings = PlotSettings()
    job = settings.proto
    job.variant = variant
    job.plot_all = True
    job.plot_drawing_sheet = True
    job.page_size = SJPS_AUTO
    job.black_and_white = black_and_white
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder).resolve() / "schematic.pdf"
        result = schematic.export_pdf(
            str(file), settings, property_popups=True, hierarchical_links=True
        )
        data = _content(file, result, "PDF")
    return data, pages_of(data)


def pages_of(data: bytes) -> int:
    """The number of the pages of a PDF file of KiCad."""
    return len(re.findall(rb"/Type\s*/Page\b", data))


def _content(file: Path, result: Any, kind: str) -> bytes:
    if not file.is_file():
        raise KicadError(
            f"KiCad made no {kind} file: {result.message.strip() or 'it gives no reason'}"
        )
    return file.read_bytes()


def shown_names(names: Iterable[str], limit: int = 40) -> str:
    names = list(names)
    return ", ".join(names[:limit]) + (f", … ({len(names)} in all)" if len(names) > limit else "")

"""Tests of the links in the documentation."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
# The README is also the page on PyPI, thus its links have the full address.
SITES = (
    "https://github.com/turbyho/kicad-workbench/blob/main/",
    "https://raw.githubusercontent.com/turbyho/kicad-workbench/main/",
)
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


def anchors(page: Path) -> set[str]:
    titles = re.findall(r"^#+ (.*)$", page.read_text(encoding="utf-8"), re.M)
    return {re.sub(r"[^\w-]", "", title.lower().replace(" ", "-")) for title in titles}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_each_link_to_a_file_of_the_project_is_correct(page):
    for link in re.findall(r"\]\(([^)]+)\)", page.read_text(encoding="utf-8")):
        base = page.parent
        assert page.name != "README.md" or link.startswith("https://"), link
        for site in SITES:
            if link.startswith(site):
                base, link = ROOT, link.removeprefix(site)
        if link.startswith("https://"):
            continue
        name, _, anchor = link.partition("#")
        target = base / name if name else page
        assert target.is_file(), link
        assert not anchor or anchor in anchors(target), link

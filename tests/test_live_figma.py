"""Live checks against the real Figma API. Excluded by default; run with: pytest -m live"""
from pathlib import Path

import pytest

from d2b.figma import FigmaError, HttpFigmaClient
from d2b.scout import Scout

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parent.parent
DESIGN_FILE = "zfkISUpUXWJ0c0BGwW6owZ"
MAKE_FILE = "sGk2yAIRalPTSwQp8G3rBb"


def _token():
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and line.split("=", 1)[0].strip() == "figma_pat":
            return line.split("=", 1)[1].strip().strip("\"'")
    pytest.skip("figma_pat not set in .env")


def test_live_scout_reads_the_real_design_file():
    result = Scout(HttpFigmaClient(_token())).scan(DESIGN_FILE)
    assert result.screens and "Go beyond and create your space" in result.screens[0].texts


def test_live_make_file_gives_actionable_error():
    with pytest.raises(FigmaError, match="Design file"):
        HttpFigmaClient(_token()).get_file_info(MAKE_FILE)

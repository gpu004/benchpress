"""Benchpress report entry: build the model, then render artifacts."""

from pathlib import Path

from report.model import build_report
from report.render import write_artifacts
from source import source_sha256

# Everything that decides a report's numbers. Files listed only here can change during a
# series, because reports are rebuilt from saved rows.
SOURCE_FILES = (
    "constants.py",
    "domain.py",
    "report/__init__.py",
    "report/model.py",
    "report/render.py",
    "source.py",
    "stats.py",
)


def report(path):
    stamp = source_sha256(Path(__file__).resolve().parent.parent, SOURCE_FILES)
    write_artifacts({**build_report(path), "report_sha256": stamp})

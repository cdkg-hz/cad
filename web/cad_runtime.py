"""Locations shared by the desktop and container workbench."""
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_ROOT = Path(os.environ.get('FOLD_DESK_EVIDENCE_ROOT', ROOT))
DWG2DXF = Path(os.environ.get('FOLD_DESK_DWG2DXF', ROOT / '_tools' / 'libredwg' / 'dwg2dxf.exe'))

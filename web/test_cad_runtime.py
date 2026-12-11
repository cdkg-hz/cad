import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CadRuntimeTest(unittest.TestCase):
    def run_with_runtime(self, script, **settings):
        env = {name: value for name, value in os.environ.items()
               if not name.startswith('FOLD_DESK_')}
        env.update({name: str(value) for name, value in settings.items()})
        env['PYTHONIOENCODING'] = 'utf-8'
        return subprocess.run([sys.executable, '-B', '-c', script],
                              cwd=Path(__file__).resolve().parent, env=env,
                              capture_output=True, text=True, encoding='utf-8', timeout=30)

    def test_tool_and_evidence_paths_are_shared_by_the_workbench(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / 'freecadcmd'
            executable.touch()
            result = self.run_with_runtime('''
import json
from app import SAMPLE
from drawing_features import DWG2DXF
from intake_recipes import ARCHIVE_ROOT
from native_unfold import SHEETMETAL, native_executables
from production_export import BRIDGE, CHINESE_FONT, ROUNDTRIP

print(json.dumps(list(map(str, (SAMPLE, ARCHIVE_ROOT, DWG2DXF, ROUNDTRIP, BRIDGE,
                                CHINESE_FONT, SHEETMETAL, *native_executables())))))
''', FOLD_DESK_EVIDENCE_ROOT=root / 'evidence', FOLD_DESK_DWG2DXF=root / 'dwg2dxf',
                FOLD_DESK_DWG_BRIDGE=root / 'bridge', FOLD_DESK_PDF_FONT=root / 'font.ttc',
                FOLD_DESK_FREECAD_CMD=executable, FOLD_DESK_SHEETMETAL=root / 'SheetMetal')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), list(map(str, (
                root / 'evidence' / 'test' / 'demo.step', root / 'evidence',
                root / 'dwg2dxf', root / 'dwg2dxf', root / 'bridge',
                root / 'font.ttc', root / 'SheetMetal', executable))))

    def test_runtime_manifest_changes_the_work_version(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / 'runtime.txt'
            script = 'from work_orders import program_version; print(program_version())'
            manifest.write_text('one\n', encoding='utf-8')
            first = self.run_with_runtime(script, FOLD_DESK_RUNTIME_MANIFEST=manifest)
            manifest.write_text('two\n', encoding='utf-8')
            second = self.run_with_runtime(script, FOLD_DESK_RUNTIME_MANIFEST=manifest)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertNotEqual(first.stdout.strip(), second.stdout.strip())

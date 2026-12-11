"""Run the project's portable FreeCAD/SheetMetal in an isolated native process."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile

from OCP.BRepTools import BRepTools
from shared_rules import material_rules

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parent / 'step-sheetmetal-spike' / 'runtime'
SHEETMETAL = Path(os.environ.get('FOLD_DESK_SHEETMETAL', RUNTIME / 'profile/data/Mod/SheetMetal'))


def native_executables():
    if executable := os.environ.get('FOLD_DESK_FREECAD_CMD'):
        path = Path(executable)
        return [path] if path.is_file() else []
    install = RUNTIME/'freecad'
    existing = sorted(install.glob('*/bin/FreeCADCmd.exe'))
    if existing:
        return existing
    downloads = RUNTIME/'downloads'
    archive = next(downloads.glob('FreeCAD_*-Windows-x86_64-py311.7z'),None)
    extractor = downloads/'7zr.exe'
    if not archive or not extractor.is_file():
        return []
    install.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=install,prefix='unpack-') as tmp:
        subprocess.run([str(extractor),'x','-y','-o'+tmp,str(archive)],cwd=tmp,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=230,check=True)
        expected = Path(tmp)/archive.stem
        if not (expected/'bin/FreeCADCmd.exe').is_file():
            raise ValueError('随包 FreeCAD 解压后缺少计算程序。')
        final = install/archive.stem
        if not final.exists():
            try:
                expected.rename(final)
            except FileExistsError:
                pass
    return sorted(install.glob('*/bin/FreeCADCmd.exe'))


def unfold_solid(solid, config, edit, material, folder, n):
    try:
        executables = native_executables()
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValueError('便携版 FreeCAD 解压失败，请确认当前目录可写且磁盘空间充足。') from exc
    addon = SHEETMETAL
    if not executables or not (addon/'SheetMetalNewUnfolder.py').exists():
        raise ValueError('缺少 FreeCAD 命令或 SheetMetal 模块，请核对当前部署的运行环境。')
    if not material:
        raise ValueError('请先确认材料再展开。')
    rules = material_rules(config, material)
    settings = dict(edit['native_unfold'], rules=rules)
    with tempfile.TemporaryDirectory(prefix='freecad-',dir=folder) as tmp:
        path = Path(tmp)
        if not BRepTools.Write_s(solid,str(path/'input.brep')):
            raise ValueError('无法传递原始实体到 FreeCAD。')
        (path/'request.json').write_text(json.dumps(settings),encoding='utf8')
        env = {**os.environ,'FOLD_NATIVE_DIR':tmp,'FOLD_ADDON':str(addon),'FREECAD_USER_HOME':tmp,
               'FREECAD_USER_DATA':tmp,'FREECAD_USER_TEMP':tmp}
        wheel = next((RUNTIME/'downloads').glob('networkx-*.whl'),None)
        if wheel:
            env['FOLD_NETWORKX_WHEEL'] = str(wheel)
        shutil.copyfile(HERE/'native_unfold.FCMacro',path/'run.FCMacro')
        shutil.copyfile(HERE/'bend_parameters.py',path/'bend_parameters.py')
        try:
            with (Path(folder)/f'{n}-native.log').open('wb') as log:
                subprocess.run([str(executables[0]),'--user-cfg','user.cfg','--system-cfg','system.cfg',
                                'run.FCMacro'],env=env,cwd=path,stdout=log,stderr=log,
                               timeout=100,check=True,stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError,OSError) as exc:
            raise ValueError('FreeCAD 展开中断，详情见本单运行记录。') from exc
        response = path/'response.json'
        if not response.is_file():
            raise ValueError('FreeCAD 未返回展开数据。')
        data = json.loads(response.read_text(encoding='utf8'))
        if data.get('error'):
            raise ValueError(data['error'])
        return data

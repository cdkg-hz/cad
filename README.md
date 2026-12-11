# 折序 · 钣金拆图工作台

## Docker 部署

先在仓库根目录的 `.env` 设置 `FOLD_DESK_PASSWORD`。用户名默认为 `admin`，可用 `FOLD_DESK_USERNAME` 修改。保存后在仓库根目录运行以下命令。

```sh
docker compose up -d --build --wait
```

启动后打开 [折序工作台](http://127.0.0.1:8765)。Linux 镜像包含 FreeCAD 钣金展开和 DWG 读写。系统要求、端口、数据卷及备份操作见 [中文 Docker 部署说明](README.docker.md)。

## Windows 启动

首次启动前，在 Windows 的「编辑账户的环境变量」中设置用户变量 `FOLD_DESK_PASSWORD`。用户名默认为 `admin`，可用用户变量 `FOLD_DESK_USERNAME` 修改。

在 Windows 64 位电脑上安装 Python 3.12，双击根目录的「启动拆图工作台.cmd」。首次运行会安装 Python 依赖，默认在本机打开 http://127.0.0.1:8765。登录后，上传自己的 STEP 或 STP 文件开始拆图。

工单、源文件、审核记录和签发包默认保存在本机的 web/data/。可用 FOLD_DESK_DATA 指定其他数据目录，用 FOLD_DESK_PORT 指定端口。

- 原生钣金展开需要另行安装 FreeCAD 和 SheetMetal。便携运行环境可放入 step-sheetmetal-spike/runtime/。
- DWG 写入需要 .NET Framework 4.8。DWG 导入和导出复核需要 LibreDWG 的 dwg2dxf.exe 及其依赖，默认位置为 _tools/libredwg/，也可通过 FOLD_DESK_DWG2DXF 指定。编译方式见 [DWG 写入桥](web/dwg_bridge/README.md)。
- 启动建立 Python 环境后，可在 web 目录用 .venv/Scripts/python.exe -m unittest discover 运行通用测试。

本地工程原件可放在 `local-assets/`，Git 会忽略该目录。

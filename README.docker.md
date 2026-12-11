# 折序工作台 · Docker 部署

本镜像提供 STEP 导入、常规钣金展开、FreeCAD／SheetMetal 原生展开、DWG 导入与 DWG 2000 导出，以及 DXF、PDF、Excel 和生产签发包。适用于 x86-64 Linux 的 Docker Engine + Compose V2，也可在启用 Linux 容器的 Docker Desktop 上运行。建议为 Docker 分配至少 4 GB 内存和 15 GB 可用构建空间，工单存储按实际订单另计。首次构建会下载依赖、解包 FreeCAD 并编译 LibreDWG，耗时取决于网络和 CPU。后续构建会复用有效的构建缓存。FreeCAD 与 SheetMetal 沿用现有版本，构建时应用工作台用来追溯原始折弯面的补丁。

## 一键启动

在仓库根目录创建 `.env`，将 `FOLD_DESK_PASSWORD` 的空值填为你自行设置的固定密码。用户名默认为 `admin`，可通过 `FOLD_DESK_USERNAME` 修改。

```dotenv
FOLD_DESK_USERNAME=admin
FOLD_DESK_PASSWORD=''
```

保存配置后，在仓库根目录运行以下命令。

```sh
docker compose up -d --build --wait
```

命令成功后，用配置的固定账号和密码登录 [折序工作台](http://127.0.0.1:8765)。会话有效期为 12 小时。更换账号或密码时更新 `.env`，再运行同一个启动命令。端口被本机 Windows 工作台或其他软件占用时，在 `.env` 中填写 `FOLD_DESK_PORT=8876`，再运行启动命令并访问 [8876 端口](http://127.0.0.1:8876)。

容器默认只向宿主机回环地址发布端口。远程服务器可在客户端运行 `ssh -N -L 8765:127.0.0.1:8765 用户名@服务器地址`，然后打开本机 8765 端口。工作台沿用本地使用模式，部署在服务器时请通过受控入口访问。

```sh
docker compose ps
docker compose logs -f --tail=100 workbench
docker compose down
```

`down` 会停止服务并保留数据卷。更新项目源码后再次执行启动命令即可重建镜像。建议升级前先备份。升级后如果旧工单显示使用较早版本的计算结果，按页面提示重算后继续处理。

## 持久化、备份与迁移

`workbench-data` 命名卷挂载到容器的 `/data`，保存 SQLite 数据库、源 STEP、规则、各版本图纸、审核记录和签发包。备份整个目录，避免遗漏数据库关联的文件。运行 `down -v` 会删除数据卷。

**备份**时先等当前计算完成。把下面的 `fold-desk-backup` 换成一个新建的空目录名称。

```sh
mkdir fold-desk-backup
docker compose stop workbench
docker compose cp workbench:/data/. ./fold-desk-backup/
docker compose start workbench
```

**恢复或迁移**时停止旧工作台，使用一个未用过的 Compose 项目名以创建新数据卷。恢复 Windows 本机工单时，将下列 `./fold-desk-backup` 换成停止 Windows 工作台后从 `web/data` 复制出的完整目录。如果 Windows 启动时配置了 `FOLD_DESK_DATA`，复制该目录。

```sh
docker compose -p fold-desk-restored create --build workbench
docker compose -p fold-desk-restored cp ./fold-desk-backup/. workbench:/data
docker compose -p fold-desk-restored run --rm --no-deps --user 0 workbench chown -R 10001:10001 /data
docker compose -p fold-desk-restored up -d --wait
```

恢复后抽查工单、规则和历史签发包。已有签发包继续按原版本下载。需要重算或重新签发的工单，按工作台提示重新核图。

### 可选的示例和归档依据

客户图纸与示例 STEP 通过只读挂载提供。例如，在仓库根目录添加下面的 `compose.override.yaml`，将外部目录 `../fold-desk-evidence` 挂到容器的 `/archive`。

```yaml
services:
  workbench:
    volumes:
      - type: bind
        source: ../fold-desk-evidence
        target: /archive
        read_only: true
        bind:
          create_host_path: false
```

可将自己的 STEP 放在挂载目录的 `test/demo.step` 作为示例。复用归档工艺时，按对应配置的相对路径准备原图，内容须与该工艺的依据一致。工作台也支持直接上传 STEP 和图纸。备份数据卷时，请另行备份挂载目录。

## 验证与排查

```sh
docker compose config -q
docker compose ps
docker compose exec workbench python -m unittest -v test_cad_runtime test_native_unfold.NativeFixture.test_native_uses_exact_nearby_angles_and_preserves_legacy_rule_tolerance test_production_export.ProductionExportTest test_issue_flow test_login
```

首次构建已包含原生展开、DWG 读写和正式签发的冒烟测试。这些测试用生成的样件和临时工单运行。上面的命令可在运行中的容器再检查中文和尺寸、DXF/PDF/Excel 生产包及签发记录。也可以在浏览器上传一份 STEP，下载核对稿后重建容器，再确认该工单仍可打开。

| 现象 | 检查方式 |
| --- | --- |
| 启动提示设置 `FOLD_DESK_PASSWORD` | 在仓库根目录的 `.env` 填写密码再启动。 |
| 构建下载失败 | 检查 Docker 的网络和代理设置，再执行启动命令。镜像构建会校验原生 CAD 下载包的 SHA-256。 |
| 容器启动后无法访问 | 查看 `docker compose ps` 和服务日志，确认容器为 `healthy`，并核对实际宿主机端口。 |
| 原生展开失败 | 在本工单运行记录中查看 FreeCAD 日志，核对已选择的固定面、板厚和折弯补偿。 |
| DWG 或生产包被拦截 | 查看工单错误，区分缺少工艺依据、文件读写失败和 DWG 回读不一致。核对通过后按工作台流程签发。 |
| 迁移后数据库不可写 | 停止工作台，在恢复用的 Compose 项目中重新执行上面的 `chown` 命令。 |

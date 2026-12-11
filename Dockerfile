# syntax=docker/dockerfile:1
FROM debian:bookworm-slim AS native-tools

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates curl libpcre2-dev patch xz-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
RUN set -eux; \
    curl -fsSL --retry 3 -o freecad.AppImage \
        https://github.com/FreeCAD/FreeCAD/releases/download/1.1.4/FreeCAD_1.1.4-Linux-x86_64-py311.AppImage; \
    echo 'f6dc6ba676e5ac96a565ebc8d657232f94c6158e85b4352141bd1a46f6b43434  freecad.AppImage' | sha256sum -c -; \
    chmod +x freecad.AppImage; \
    ./freecad.AppImage --appimage-extract >/dev/null; \
    mv squashfs-root /opt/freecad; \
    test -x /opt/freecad/usr/bin/freecadcmd; \
    sed -i 's/^"${MAIN}" "\$@"$/exec "${MAIN}" "$@"/' /opt/freecad/AppRun; \
    grep -Fxq 'exec "${MAIN}" "$@"' /opt/freecad/AppRun; \
    rm freecad.AppImage

COPY docker/sheetmetal-bend-info.patch ./
RUN set -eux; \
    curl -fsSL --retry 3 -o sheetmetal.tar.gz \
        https://codeload.github.com/shaise/FreeCAD_SheetMetal/tar.gz/6b8ad8986671f6eba438fa024858ece401b6cd96; \
    echo 'c5d2955fc95d993e2209f226c4a39e0325ab86d522f18dce57cf5109838dfba8  sheetmetal.tar.gz' | sha256sum -c -; \
    mkdir /opt/SheetMetal; \
    tar -xzf sheetmetal.tar.gz --strip-components=1 -C /opt/SheetMetal; \
    patch --batch --fuzz=0 -d /opt/SheetMetal -p1 < sheetmetal-bend-info.patch; \
    test -f /opt/SheetMetal/SheetMetalNewUnfolder.py; \
    rm sheetmetal.tar.gz; \
    curl -fsSL --retry 3 -o /opt/networkx-3.6.1-py3-none-any.whl \
        https://files.pythonhosted.org/packages/9e/c9/b2622292ea83fbb4ec318f5b9ab867d0a28ab43c5717bb85b0a5f6b3b0a4/networkx-3.6.1-py3-none-any.whl; \
    echo 'd47fbf302e7d9cbbb9e2555a0d267983d2aa476bac30e90dfbe5669bd57f3762  /opt/networkx-3.6.1-py3-none-any.whl' | sha256sum -c -

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends pkg-config; \
    rm -rf /var/lib/apt/lists/*; \
    curl -fsSL --retry 3 -o libredwg.tar.xz \
        https://github.com/LibreDWG/libredwg/releases/download/0.14/libredwg-0.14.tar.xz; \
    echo '62ebb73b984f865960f20ed26619ea5f8789d5e3fd088fa40a2598384da81275  libredwg.tar.xz' | sha256sum -c -; \
    tar -xJf libredwg.tar.xz; \
    cd libredwg-0.14; \
    ./configure --disable-bindings --disable-python --disable-docs --disable-shared --enable-static

RUN set -eux; \
    cd libredwg-0.14; \
    make -j2 CFLAGS='-O1 -g0' -C src; \
    make -j2 CFLAGS='-O1 -g0' -C programs dwg2dxf; \
    install -m 0755 programs/dwg2dxf /usr/local/bin/dwg2dxf; \
    install -Dm0644 COPYING /usr/local/share/licenses/libredwg/COPYING; \
    /usr/local/bin/dwg2dxf --version

FROM mcr.microsoft.com/dotnet/sdk:10.0-noble AS dwg-bridge
WORKDIR /build
COPY web/dwg_bridge/DrawingBridge.csproj ./
RUN dotnet restore --runtime linux-x64 -p:SelfContained=true
COPY web/dwg_bridge/DrawingBridge.cs ./
RUN dotnet publish --no-restore --configuration Release --runtime linux-x64 \
    --self-contained true --output /opt/dwg-bridge

FROM python:3.12-slim-bookworm AS app

RUN apt-get update && apt-get install -y --no-install-recommends \
        fontconfig fonts-wqy-zenhei libegl1 libgl1 libglu1-mesa libgomp1 libgssapi-krb5-2 \
        libicu72 libnss3 libpcre2-8-0 libssl3 libx11-xcb1 libxcb-cursor0 libxcb-icccm4 \
        libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-xinerama0 libxcb-xkb1 \
        libxkbcommon-x11-0 libxrender1 xauth xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --user-group app \
    && install -d -o app -g app /data /archive

WORKDIR /app/web
COPY web/requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt

COPY --from=native-tools /opt/freecad /opt/freecad
COPY --from=native-tools /opt/SheetMetal /opt/SheetMetal
COPY --from=native-tools /opt/networkx-3.6.1-py3-none-any.whl /opt/
COPY --from=native-tools /usr/local/bin/dwg2dxf /usr/local/bin/dwg2dxf
COPY --from=native-tools /usr/local/share/licenses/ /usr/local/share/licenses/
COPY --from=dwg-bridge /opt/dwg-bridge /opt/dwg-bridge
COPY web/dwg_bridge/ACadSharp-LICENSE.txt /usr/local/share/licenses/ACadSharp.txt
COPY --chmod=0755 docker/freecadcmd /usr/local/bin/fold-desk-freecadcmd

ENV FOLD_DESK_DATA=/data \
    FOLD_DESK_EVIDENCE_ROOT=/archive \
    FOLD_DESK_HOST=0.0.0.0 \
    FOLD_DESK_PORT=8765 \
    FOLD_DESK_DWG2DXF=/usr/local/bin/dwg2dxf \
    FOLD_DESK_DWG_BRIDGE=/opt/dwg-bridge/DrawingBridge \
    FOLD_DESK_FREECAD_CMD=/usr/local/bin/fold-desk-freecadcmd \
    FOLD_DESK_SHEETMETAL=/opt/SheetMetal \
    FOLD_DESK_PDF_FONT=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc \
    FOLD_DESK_RUNTIME_MANIFEST=/opt/cad-runtime.sha256 \
    FOLD_NETWORKX_WHEEL=/opt/networkx-3.6.1-py3-none-any.whl \
    HOME=/home/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN sha256sum "$FOLD_DESK_DWG2DXF" "$FOLD_DESK_FREECAD_CMD" \
        /opt/freecad/AppRun /opt/freecad/usr/bin/freecadcmd /opt/freecad/packages.txt \
        "$FOLD_DESK_SHEETMETAL/SheetMetalNewUnfolder.py" "$FOLD_NETWORKX_WHEEL" \
        "$FOLD_DESK_DWG_BRIDGE" /opt/dwg-bridge/DrawingBridge.dll \
        /opt/dwg-bridge/ACadSharp.dll /opt/dwg-bridge/DrawingBridge.deps.json \
        "$FOLD_DESK_PDF_FONT" requirements.txt \
        > "$FOLD_DESK_RUNTIME_MANIFEST" \
    && python --version >> "$FOLD_DESK_RUNTIME_MANIFEST" \
    && python -m pip freeze --all >> "$FOLD_DESK_RUNTIME_MANIFEST"

COPY web/*.py web/intake_recipes.json web/native_unfold.FCMacro ./
COPY web/static/ ./static/
COPY web/templates/login.html ./templates/

USER app
RUN python -m unittest -v \
        test_native_unfold.NativeFixture.test_native_uses_exact_nearby_angles_and_preserves_legacy_rule_tolerance \
        test_production_export.ProductionExportTest.test_independent_dwg_reader_preserves_chinese_and_dimensions \
        test_issue_flow test_login
EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=4s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import json,urllib.request; response=urllib.request.urlopen('http://127.0.0.1:8765/api/health',timeout=3); health=json.load(response); raise SystemExit(0 if health.get('app')=='fold-desk' and health.get('work_version') else 1)"]
CMD ["python", "app.py"]

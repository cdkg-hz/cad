$ErrorActionPreference = "Stop"
$appDir = $PSScriptRoot
$port = if ($env:FOLD_DESK_PORT) { [int]$env:FOLD_DESK_PORT } else { 8765 }
$url = "http://127.0.0.1:$port"
$python = Join-Path $appDir ".venv\Scripts\python.exe"
$bundled = Join-Path (Split-Path $appDir -Parent) "python\python.exe"
if (Test-Path -LiteralPath $bundled) { $python = $bundled }
$logs = if ($env:FOLD_DESK_DATA) { $env:FOLD_DESK_DATA } else { Join-Path $appDir "data" }

function Test-Workbench {
    try { return (Invoke-RestMethod -TimeoutSec 2 -Uri "$url/api/health").app -eq "fold-desk" }
    catch { return $false }
}

function Test-UploadApi {
    try {
        $catalog = Invoke-RestMethod -TimeoutSec 5 -Uri "$url/api/process-templates"
        $preview = Invoke-WebRequest -UseBasicParsing -Method Options -TimeoutSec 5 -Uri "$url/api/step-preview"
        $health = Invoke-RestMethod -TimeoutSec 5 -Uri "$url/api/health"
        if (-not $health.work_version -or -not (Test-Path -LiteralPath $python)) { return $false }
        Push-Location -LiteralPath $appDir
        try { $installedVersion = & $python -B -c "from work_orders import program_version; print(program_version())" }
        finally { Pop-Location }
        return ($health.work_version -eq $installedVersion -and $health.drawing_workflow -eq 1 -and $null -ne $catalog.PSObject.Properties['templates'] -and
            ($preview.Headers['Allow'] -join ',') -match '\bPOST\b')
    } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 404) { return $false }
        throw
    }
}

$running = Test-Workbench
if ($running -and -not (Test-UploadApi)) {
    $listener = Get-NetTCPConnection -State Listen -LocalAddress '127.0.0.1' -LocalPort $port
    $server = Get-Process -Id $listener.OwningProcess
    $info = Get-CimInstance Win32_Process -Filter "ProcessId = $($server.Id)"
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($info.ParentProcessId)"
    # A Windows venv can delegate its listening socket to the base Python child.
    $scriptArg = [regex]::Escape((Join-Path $appDir 'app.py'))
    if (($info.ExecutablePath -ne $python -and $parent.ExecutablePath -ne $python) -or
        $info.CommandLine -notmatch ('\s"?(app\.py|' + $scriptArg + ')"?\s*$')) {
        throw "Another workbench owns port $port. Close that instance or select its port explicitly."
    }
    $orders = Invoke-RestMethod -TimeoutSec 30 -Uri "$url/api/jobs"
    if ($orders | Where-Object { $_.state -eq 'processing' }) {
        throw "The old workbench is still processing an order. Run the launcher when it finishes."
    }
    if ($orders | Where-Object { -not (Test-Path -LiteralPath (Join-Path $logs $_.id) -PathType Container) }) {
        throw "The workbench on port $port uses another order directory. Check FOLD_DESK_DATA."
    }
    $server.Kill()
    if (-not $server.WaitForExit(10000)) { throw "The old workbench on port $port did not exit." }
    $running = $false
}

if (-not $running) {
    if (-not (Test-Path -LiteralPath $python)) {
        & py -3.12 -m venv (Join-Path $appDir ".venv")
        if ($LASTEXITCODE -ne 0) { throw "Python 3.12 (64-bit) is required." }
    }
    & $python -c "from importlib.util import find_spec; import sys; sys.exit(0 if all(find_spec(p) for p in ['OCP','ezdxf','flask','numpy','shapely','waitress','openpyxl','xlrd','reportlab']) else 1)"
    if ($LASTEXITCODE -ne 0) {
        & $python -m pip install -r (Join-Path $appDir "requirements.txt")
        if ($LASTEXITCODE -ne 0) { throw "Could not install the required Python packages." }
    }
    [void][IO.Directory]::CreateDirectory($logs)
    $process = Start-Process -FilePath $python -WorkingDirectory $appDir -ArgumentList ('"{0}"' -f (Join-Path $appDir 'app.py')) -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "server.out.log") -RedirectStandardError (Join-Path $logs "server.err.log")
    for ($n=0; $n -lt 40; $n++) {
        if (Test-Workbench) { break }
        if ($process.HasExited) { throw "Workbench failed to start. See server.err.log in $logs" }
        Start-Sleep -Milliseconds 250
    }
    if (-not (Test-Workbench) -or -not (Test-UploadApi)) { throw "Workbench upload API did not start on $url. See $logs" }
}
Start-Process $url

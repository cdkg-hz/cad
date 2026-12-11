param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_-]*$')]
    [string]$RunName,

    [string]$ParametersJson,
    [string]$PrimaryPartsJson,
    [string]$SecondaryPartsJson,
    [ValidateRange(1,3600)]
    [int]$TimeoutSeconds = 300
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $PrimaryPartsJson) { $PrimaryPartsJson = Join-Path $root 'output/step_analysis/left-panel/parts.json' }
if (-not $SecondaryPartsJson) { $SecondaryPartsJson = Join-Path $root 'output/step_analysis/mixed-cabinet/parts.json' }
$primary = (Get-Item -LiteralPath $PrimaryPartsJson).FullName
$secondary = (Get-Item -LiteralPath $SecondaryPartsJson).FullName
$exe = Get-Item -LiteralPath (Join-Path $root 'runtime/freecad/FreeCAD_1.1.4-Windows-x86_64-py311/bin/FreeCADCmd.exe')
$profile = Join-Path $root 'runtime/profile'
$outRoot = Join-Path $root 'output/sheetmetal_conversion'
$configRoot = Join-Path $profile 'sheetmetal-conversion'
$tempDir = Join-Path $profile 'temp'
New-Item -ItemType Directory -Force -Path $outRoot,$configRoot,$tempDir | Out-Null
$out = Join-Path $outRoot $RunName
New-Item -ItemType Directory -Path $out | Out-Null
$log = Join-Path $out 'launcher.log'

$start = [Diagnostics.ProcessStartInfo]::new($exe.FullName)
$start.WorkingDirectory = $exe.DirectoryName
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.Environment['FREECAD_USER_HOME'] = $profile
$start.Environment['FREECAD_USER_DATA'] = Join-Path $profile 'data'
$start.Environment['FREECAD_USER_TEMP'] = $tempDir
$start.Environment['STEP_SHEETMETAL_SPIKE_OUTPUT'] = $out
$start.Environment['STEP_SM_PRIMARY'] = $primary
$start.Environment['STEP_SM_SECONDARY'] = $secondary
$start.Environment['STEP_SM_PARAMETERS'] = if ($ParametersJson) { (Get-Item -LiteralPath $ParametersJson).FullName } else { '' }
foreach ($arg in @('--user-cfg', (Join-Path $configRoot "$RunName-user.cfg"),
                   '--system-cfg', (Join-Path $configRoot "$RunName-system.cfg"),
                   '--log-file', (Join-Path $out 'freecad.log'), (Join-Path $PSScriptRoot 'convert_sheetmetal.FCMacro'))) {
    $start.ArgumentList.Add($arg)
}
@("executable=$($start.FileName)", "arguments=$($start.ArgumentList -join ' | ')", "primary=$primary", "secondary=$secondary",
  "parameters=$($start.Environment['STEP_SM_PARAMETERS'])", "started_utc=$([DateTimeOffset]::UtcNow.ToString('o'))") |
    Set-Content -LiteralPath $log -Encoding utf8

$proc = [Diagnostics.Process]::Start($start)
try {
    "pid=$($proc.Id)" | Add-Content -LiteralPath $log -Encoding utf8
    $stdout = $proc.StandardOutput.ReadToEndAsync()
    $stderr = $proc.StandardError.ReadToEndAsync()
    $done = $proc.WaitForExit(1000 * $TimeoutSeconds)
    if (-not $done) { $proc.Kill($true); $proc.WaitForExit() }
    $stdout.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $out 'stdout.log') -Encoding utf8
    $stderr.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $out 'stderr.log') -Encoding utf8
    "exit_code=$($proc.ExitCode); timeout=$(-not $done); ended_utc=$([DateTimeOffset]::UtcNow.ToString('o'))" |
        Add-Content -LiteralPath $log -Encoding utf8
    $file = Join-Path $out 'conversion_results.json'
    if (-not $done -or $proc.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "SheetMetal macro failed. See $out"
    }
    $result = Get-Content -LiteralPath $file -Raw -Encoding utf8 | ConvertFrom-Json
    if ($result.analysis_status -ne 'completed' -or $result.runtime.mode -ne 'cmd' -or $result.runtime.pid -ne $proc.Id) {
        throw "Missing completion evidence for FreeCADCmd. See $out"
    }
    foreach ($item in $result.sources) {
        Write-Output $item.step
        $item.parts | Select-Object part_id,screening_status,@{n='conversion';e={$_.conversion.status}} | Format-Table
    }
    Write-Output "Results: $file"
} finally {
    $proc.Dispose()
}

param(
    [Parameter(Mandatory)]
    [string]$StepPath,

    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_-]*$')]
    [string]$OutputName,

    [ValidateRange(1,3600)]
    [int]$TimeoutSeconds = 180
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Get-Item -LiteralPath $StepPath
if ($source.PSIsContainer -or $source.Extension -notin '.step','.stp') { throw "Expected a STEP file: $StepPath" }
$exe = Get-Item -LiteralPath (Join-Path $root 'runtime/freecad/FreeCAD_1.1.4-Windows-x86_64-py311/bin/FreeCADCmd.exe')
$macro = Join-Path $PSScriptRoot 'inspect_step.FCMacro'
$profile = Join-Path $root 'runtime/profile'
$outputRoot = Join-Path $root 'output/step_analysis'
$configRoot = Join-Path $profile 'step-analysis'
$temporary = Join-Path $profile 'temp'
New-Item -ItemType Directory -Force -Path $outputRoot,$configRoot,$temporary | Out-Null
$output = Join-Path $outputRoot $OutputName
New-Item -ItemType Directory -Path $output | Out-Null
$log = Join-Path $output 'launcher.log'
$resultPath = Join-Path $output 'parts.json'

$start = [Diagnostics.ProcessStartInfo]::new($exe.FullName)
$start.WorkingDirectory = $exe.DirectoryName
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.Environment['FREECAD_USER_HOME'] = $profile
$start.Environment['FREECAD_USER_DATA'] = Join-Path $profile 'data'
$start.Environment['FREECAD_USER_TEMP'] = $temporary
$start.Environment['STEP_SHEETMETAL_SPIKE_INPUT'] = $source.FullName
$start.Environment['STEP_SHEETMETAL_SPIKE_OUTPUT'] = $output
foreach ($arg in @('--user-cfg', (Join-Path $configRoot "$OutputName-user.cfg"),
                   '--system-cfg', (Join-Path $configRoot "$OutputName-system.cfg"),
                   '--log-file', (Join-Path $output 'freecad.log'), $macro)) {
    $start.ArgumentList.Add($arg)
}

@("executable=$($start.FileName)",
  "arguments=$($start.ArgumentList -join ' | ')",
  "step=$($source.FullName)",
  "started_utc=$([DateTimeOffset]::UtcNow.ToString('o'))") | Set-Content -LiteralPath $log -Encoding utf8

$process = [Diagnostics.Process]::Start($start)
try {
    "pid=$($process.Id)" | Add-Content -LiteralPath $log -Encoding utf8
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    $exited = $process.WaitForExit(1000 * $TimeoutSeconds)
    if (-not $exited) {
        $process.Kill($true)
        $process.WaitForExit()
    }
    $stdout.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $output 'stdout.log') -Encoding utf8
    $stderr.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $output 'stderr.log') -Encoding utf8
    $exitCode = $process.ExitCode
    "exit_code=$exitCode; timeout=$(-not $exited); ended_utc=$([DateTimeOffset]::UtcNow.ToString('o'))" |
        Add-Content -LiteralPath $log -Encoding utf8

    if (-not $exited -or $exitCode -ne 0 -or -not (Test-Path -LiteralPath $resultPath -PathType Leaf)) {
        throw "STEP analysis failed. See logs in $output"
    }
    $result = Get-Content -LiteralPath $resultPath -Raw -Encoding utf8 | ConvertFrom-Json
    if ($result.analysis_status -ne 'completed' -or $result.runtime.mode -ne 'cmd' -or $result.runtime.pid -ne $process.Id) {
        throw "Missing completion evidence for the FreeCADCmd process. See $log"
    }
    Write-Output "$($source.Name): $($result.summary.unique_part_count) part definitions, $($result.summary.part_instance_count) instances"
    Write-Output "parts.json: $resultPath"
} finally {
    $process.Dispose()
}

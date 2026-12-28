# Measure time from process start until the "MP3 Tag Editor" window is visible.
#
#   .\bench\launch_time.ps1 -Exe .\dist\MP3TagEditor.exe
#   .\bench\launch_time.ps1 -Exe .\.venv\Scripts\pythonw.exe -ArgLine main.py
#
# The window is found by its title because both the PyInstaller one-file bootloader and
# the venv launcher start the real app as a child process. Each run closes only the
# window it opened and the launcher it started.
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [string]$ArgLine = "",
    [int]$Runs = 3
)

$title = "MP3 Tag Editor"
$workDir = Split-Path -Parent $PSScriptRoot

for ($i = 1; $i -le $Runs; $i++) {
    $before = @(Get-Process | Where-Object { $_.MainWindowTitle -eq $title } | ForEach-Object { $_.Id })
    $watch = [Diagnostics.Stopwatch]::StartNew()
    if ($ArgLine) {
        $launcher = Start-Process -FilePath $Exe -ArgumentList $ArgLine -WorkingDirectory $workDir -PassThru
    } else {
        $launcher = Start-Process -FilePath $Exe -WorkingDirectory $workDir -PassThru
    }

    $elapsed = -1
    $windowId = 0
    while ($watch.ElapsedMilliseconds -lt 20000) {
        $window = Get-Process |
            Where-Object { $_.MainWindowTitle -eq $title -and $before -notcontains $_.Id } |
            Select-Object -First 1
        if ($window) {
            $elapsed = $watch.ElapsedMilliseconds
            $windowId = $window.Id
            break
        }
        Start-Sleep -Milliseconds 15
    }
    Write-Output ("run {0}: window visible after {1} ms" -f $i, $elapsed)

    if ($windowId -ne 0) { Stop-Process -Id $windowId -Force -ErrorAction SilentlyContinue }
    Stop-Process -Id $launcher.Id -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 800
}

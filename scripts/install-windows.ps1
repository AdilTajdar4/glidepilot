<#
.SYNOPSIS
    Installs GlidePilot for the current user. No administrator rights are needed.
.DESCRIPTION
    Creates a private Python environment in %LOCALAPPDATA%\GlidePilot, installs this
    checkout into it, and adds Start Menu and desktop shortcuts.
.PARAMETER Model
    Ollama vision model to download when Ollama is installed.
.PARAMETER SkipModel
    Do not download a model.
.PARAMETER Uninstall
    Remove the environment and shortcuts. Settings and logs in ~\.glidepilot are kept.
#>
[CmdletBinding()]
param(
    [string]$Model = 'qwen2.5vl',
    [switch]$SkipModel,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$InstallDir = Join-Path $env:LOCALAPPDATA 'GlidePilot'
$VenvDir = Join-Path $InstallDir 'venv'
$Launcher = Join-Path $InstallDir 'start-glidepilot.bat'
$Shortcuts = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'GlidePilot.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'GlidePilot.lnk')
)

function Find-Python {
    # "python" can be the Microsoft Store placeholder, so each candidate must really run.
    $candidates = @(
        @('py', '-3'),
        @('python'),
        @('python3')
    )
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        $prefix = @($candidate | Select-Object -Skip 1)
        $command = Get-Command "$exe.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $command) { continue }
        try {
            # Avoid round-tripping Unicode paths through the console code page.
            $code = "import sys; print(310 if sys.version_info >= (3, 10) else 0)"
            $version = & $command.Source @prefix -c $code 2>$null
            if ($LASTEXITCODE -eq 0 -and $version -eq '310') {
                return @{ Path = $command.Source; Prefix = $prefix }
            }
        } catch {
            Write-Verbose "$exe could not be started: $_"
        }
    }
    return $null
}

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments, [string]$Failure)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw $Failure }
}

if ($Uninstall) {
    foreach ($item in @($VenvDir, $Launcher) + $Shortcuts) {
        if (Test-Path -LiteralPath $item) { Remove-Item -LiteralPath $item -Recurse -Force }
    }
    Write-Host 'GlidePilot was removed. Settings and logs are still in' (Join-Path $HOME '.glidepilot')
    return
}

$Source = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Source 'pyproject.toml'))) {
    throw 'Run this script from the scripts folder of the GlidePilot download.'
}

$Python = Find-Python
if (-not $Python) {
    Write-Host 'Python 3.10 or newer is required. Install it with:' -ForegroundColor Yellow
    Write-Host '    winget install Python.Python.3.12'
    Write-Host 'Then open a new PowerShell window and run this script again.'
    exit 1
}
Write-Host "Using $($Python.Path)"

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Invoke-Checked $Python.Path ($Python.Prefix + @('-m', 'venv', $VenvDir)) 'The Python environment could not be created.'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
Write-Host 'Installing GlidePilot...'
Invoke-Checked $VenvPython @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check',
    '--upgrade', "$Source[desktop]") 'GlidePilot could not be installed.'

Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'start-glidepilot.bat') -Destination $Launcher -Force
$shell = New-Object -ComObject WScript.Shell
foreach ($path in $Shortcuts) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $Launcher
    $shortcut.WorkingDirectory = $InstallDir
    $shortcut.Description = 'Start GlidePilot'
    $shortcut.Save()
}

$ollama = Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($ollama) {
    if (-not $SkipModel) {
        Write-Host "Downloading the free local model $Model (several GB, only once)..."
        & $ollama.Source pull $Model
        if ($LASTEXITCODE -ne 0) {
            Write-Host "The download failed. Try later with: ollama pull $Model" -ForegroundColor Yellow
        }
    }
} else {
    Write-Host ''
    Write-Host 'GlidePilot needs a vision model. Pick one:' -ForegroundColor Yellow
    Write-Host "  Local and private:  winget install Ollama.Ollama, then: ollama pull $Model"
    Write-Host '  Google free tier:   see "Google Gemini" in README.md'
}

Write-Host ''
Write-Host 'Checking this computer:'
$GlidePilot = Join-Path $VenvDir 'Scripts\glidepilot.exe'
& $GlidePilot doctor
if ($LASTEXITCODE -ne 0) {
    Write-Warning 'Installed, but some checks failed. Review the results above before starting.'
    exit 1
}
Write-Host ''
Write-Host 'Installed. Start GlidePilot from the desktop shortcut.' -ForegroundColor Green
exit 0

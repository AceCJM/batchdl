<#
.SYNOPSIS
    Install batchdl for the current Windows user.

.DESCRIPTION
    Copies batchdl to %LOCALAPPDATA%\Programs\batchdl, adds a `batchdl` command to your
    PATH, and starts the background downloader now and each time you sign in (through a
    shortcut in your Startup folder). Needs Python 3.9 or later; nothing else is installed.

        powershell -ExecutionPolicy Bypass -File install.ps1              install or upgrade
        powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall   remove it

    Uninstalling keeps your settings (%APPDATA%\batchdl) and history (%LOCALAPPDATA%\batchdl).

.PARAMETER InstallDir
    Where to install. Default: %LOCALAPPDATA%\Programs\batchdl

.PARAMETER NoPath
    Do not add the install folder to your user PATH.

.PARAMETER NoStartup
    Do not start the downloader when you sign in.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\batchdl'),
    [switch]$Uninstall,
    [switch]$NoPath,
    [switch]$NoStartup
)
$ErrorActionPreference = 'Stop'

$AppDir = Join-Path $InstallDir 'app'
$Launcher = Join-Path $InstallDir 'batchdl.cmd'
$Shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'batchdl.lnk'
$SrcDir = $PSScriptRoot

function Find-Python {
    # Returns the full path of a python.exe that is 3.9 or later and has sqlite3.
    $check = 'import sys, sqlite3; assert sys.version_info >= (3, 9); print(sys.executable)'
    $candidates = @(
        @{ Exe = 'py'; Args = @('-3') },
        @{ Exe = 'python'; Args = @() },
        @{ Exe = 'python3'; Args = @() }
    )
    foreach ($c in $candidates) {
        if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
        try {
            $out = & $c.Exe @($c.Args + @('-c', $check)) 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path -LiteralPath ($out | Select-Object -Last 1))) {
                return ($out | Select-Object -Last 1).Trim()
            }
        } catch { }
    }
    return $null
}

function Get-UserPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    $value = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $key.Close()
    return [string]$value
}

function Set-UserPath([string]$Value) {
    # Written as REG_EXPAND_SZ so entries such as %USERPROFILE%\bin keep working.
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    $key.SetValue('Path', $Value, [Microsoft.Win32.RegistryValueKind]::ExpandString)
    $key.Close()
    # Tell Explorer and new terminals that the environment changed.
    [Environment]::SetEnvironmentVariable('BATCHDL_INSTALL_TMP', '1', 'User')
    [Environment]::SetEnvironmentVariable('BATCHDL_INSTALL_TMP', $null, 'User')
}

function Stop-Daemon([string]$Python) {
    if (-not (Test-Path -LiteralPath (Join-Path $AppDir 'batchdl.py'))) { return }
    $code = "import sys, time; sys.path.insert(0, sys.argv[1]); from batchdl import ipc`n" +
            "try: ipc.call('shutdown', timeout=5)`nexcept Exception: sys.exit(3)`n" +
            "for _ in range(60):`n    if not ipc.ping(timeout=1): break`n    time.sleep(0.5)"
    & $Python -c $code $AppDir
    if ($LASTEXITCODE -eq 0) { Write-Host 'Stopped the running downloader (downloads resume when it starts).' }
}

$Python = Find-Python

if ($Uninstall) {
    if ($Python) { Stop-Daemon $Python }
    Remove-Item -LiteralPath $Shortcut -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $InstallDir) { Remove-Item -LiteralPath $InstallDir -Recurse -Force }
    $parts = (Get-UserPath) -split ';' | Where-Object { $_ -and ($_.TrimEnd('\') -ne $InstallDir.TrimEnd('\')) }
    if (-not $NoPath) { Set-UserPath ($parts -join ';') }
    Write-Host 'batchdl removed. Settings and history remain in %APPDATA%\batchdl and %LOCALAPPDATA%\batchdl.'
    exit 0
}

if (-not $Python) {
    Write-Host 'batchdl needs Python 3.9 or later. Install it from https://www.python.org/downloads/'
    Write-Host 'or with:  winget install Python.Python.3.13'
    Write-Host 'then run this installer again.'
    exit 1
}
if (-not (Test-Path -LiteralPath (Join-Path $SrcDir 'batchdl\tui.py'))) {
    Write-Host "Run this from the batchdl folder (the one containing batchdl.py)."
    exit 1
}
$PythonW = Join-Path (Split-Path $Python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $PythonW)) { $PythonW = $Python }
Write-Host "Using Python: $Python"

Stop-Daemon $Python

Write-Host "Installing to $InstallDir"
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
if (Test-Path -LiteralPath (Join-Path $AppDir 'batchdl')) {
    Remove-Item -LiteralPath (Join-Path $AppDir 'batchdl') -Recurse -Force
}
Copy-Item -LiteralPath (Join-Path $SrcDir 'batchdl') -Destination $AppDir -Recurse
Copy-Item -LiteralPath (Join-Path $SrcDir 'batchdl.py') -Destination $AppDir -Force
Get-ChildItem -LiteralPath $AppDir -Recurse -Directory -Filter '__pycache__' |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# The `batchdl` command. cmd.exe reads .cmd files in the OEM code page.
$oem = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
$cmd = "@echo off`r`n`"$Python`" `"$AppDir\batchdl.py`" %*`r`n"
[IO.File]::WriteAllText($Launcher, $cmd, $oem)

if (-not $NoStartup) {
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($Shortcut)
    $lnk.TargetPath = $PythonW
    $lnk.Arguments = "`"$AppDir\batchdl.py`" daemon --quiet"
    $lnk.WorkingDirectory = $AppDir
    $lnk.Description = 'batchdl background downloader'
    $lnk.Save()
    Write-Host 'The downloader starts each time you sign in (shortcut in your Startup folder).'
} else {
    Remove-Item -LiteralPath $Shortcut -Force -ErrorAction SilentlyContinue
}

# Start it now, detached from this window.
$code = "import sys; sys.path.insert(0, sys.argv[1]); from batchdl import daemon`n" +
        "ok, how = daemon.start_background()`nprint('Downloader running.' if ok else 'Could not start the downloader; batchdl starts it when you run it.')"
& $Python -c $code $AppDir

if (-not $NoPath) {
    $parts = (Get-UserPath) -split ';' | Where-Object { $_ }
    if (-not ($parts | Where-Object { $_.TrimEnd('\') -eq $InstallDir.TrimEnd('\') })) {
        Set-UserPath ((@($parts) + $InstallDir) -join ';')
        Write-Host "Added $InstallDir to your PATH. Open a new terminal window to use it."
    }
}

Write-Host ''
Write-Host 'Done. Run:  batchdl'
Write-Host '(Windows Terminal is recommended; the classic console works too.)'

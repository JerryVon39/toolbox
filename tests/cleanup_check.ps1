# Run via Windows PowerShell -STA against a staged Windows x64 build.
param([Parameter(Mandatory)][string]$Stage)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$Stage = (Resolve-Path -LiteralPath $Stage).Path
$dir = Join-Path ([IO.Path]::GetTempPath()) ('toolbox-cleanup-test-' + [Guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($dir) | Out-Null
$previous = $env:TOOLBOX_DATA_DIR
$env:TOOLBOX_DATA_DIR = $dir
try {
    $python = Join-Path $Stage 'runtime\python.exe'
    $cleanup = Join-Path $Stage 'toolbox\cleanup.py'
    $fixture = Join-Path $dir 'fixture.py'
    @"
import sys
sys.path.insert(0, sys.argv[1])
from toolbox import config as c, ownership
from toolbox.cleanup import known_files
for files in known_files().values():
    for file in files:
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(b"test")
for group, path in [
    ("components", c.COMPONENTS_DIR / "managed/pandoc-abc"),
    ("runtime", c.COMPONENTS_DIR / "whisper-abc"),
    ("models", c.DEFAULT_WHISPER_DIR / "base.pt"),
    ("temp", c.DEFAULT_WHISPER_DIR / ".toolbox-base.pt.part"),
    ("outputs", next(iter(c.OUTPUT_DIRS.values())) / "published.txt")
]:
    file = path / "fixture" if group in {"components","runtime"} else path
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_bytes(b"test")
    ownership.record(path, group)
"@ | Set-Content -LiteralPath $fixture -Encoding Ascii
    & $python -I -B $fixture $Stage
    if ($LASTEXITCODE) { throw "Fixture failed" }
    $assembly = [Reflection.Assembly]::LoadFrom((Join-Path $Stage 'Toolbox.exe'))
    $type = $assembly.GetType('ToolboxDesktop.LocalCleanup', $true)
    $app = $assembly.GetType('ToolboxDesktop.Program', $true)
    $app.GetField('AppDir', 'Static,NonPublic').SetValue($null, $Stage)
    $form = $type.GetConstructors('Instance,NonPublic')[0].Invoke([object[]]@([string]$dir, $true, $null))
    try {
        $preset = $form.Controls | Where-Object { $_ -is [Windows.Forms.ComboBox] }
        $boxes = @($form.Controls | Where-Object { $_ -is [Windows.Forms.CheckBox] })
        if ($boxes.Count -ne 8 -or $preset.SelectedIndex -ne 0) { throw 'Invalid defaults' }
        $sets = @('', 'components,runtime,models,temp', 'components,runtime,models,temp,logs,settings,history')
        foreach ($index in 0..2) {
            $preset.SelectedIndex = $index
            $active = @($boxes | Where-Object Checked | ForEach-Object { $_.Tag.key })
            if (($active -join ',') -ne $sets[$index]) { throw "Unexpected preset $index $active" }
        }
        $boxes[7].Checked = $true
        if ($preset.SelectedIndex -ne 3) { throw 'Expected custom selection' }
        $preset.SelectedIndex = 1
        if ($boxes[7].Checked) { throw 'Output deletion remained selected' }
    } finally { $form.Dispose() }
    $result = & $python -I -B $cleanup --remove components runtime models temp | ConvertFrom-Json
    if ($LASTEXITCODE -or $result.freed -ne 16 -or $result.errors.Count) { throw 'Unexpected cleanup result' }
    $remaining = & $python -I -B $cleanup | ConvertFrom-Json
    $names = @($remaining.groups | Where-Object size | ForEach-Object key)
    if (($names -join ',') -ne 'logs,settings,history,outputs') { throw 'Incorrect retained data' }
    Write-Output 'PASS desktop cleanup presets, custom selection, output protection and retained files'
} finally {
    $env:TOOLBOX_DATA_DIR = $previous
    $parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    $target = (Resolve-Path -LiteralPath $dir).Path
    if ((Split-Path -Parent $target) -eq $parent -and (Split-Path -Leaf $target) -match '^toolbox-cleanup-test-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}

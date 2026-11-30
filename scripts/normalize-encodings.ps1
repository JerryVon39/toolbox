# Normalize PowerShell/Inno/CMD files to UTF-8 (BOM for .ps1/.iss, no BOM for .bat/.cmd) with CRLF.
# Windows PowerShell 5.1 decodes .ps1 files WITHOUT a UTF-8 BOM as ANSI/GBK;
# UTF-8 Chinese then corrupts braces/quotes and the parser reports bogus errors.
# cmd.exe in turn must NOT see a UTF-8 BOM at the start of .bat/.cmd.
# Run this after editing any .ps1/.iss/.cmd/.bat in the repo.
param(
    [string[]]$Path = @(
        'scripts\*.ps1',
        'tests\*.ps1',
        'installer\*.iss',
        'scripts\*.cmd',
        '*.bat'
    )
)

$ErrorActionPreference = 'Stop'
$utf8Bom = New-Object System.Text.UTF8Encoding($true)
$changed = @()

foreach ($pattern in $Path) {
    $files = @(Get-ChildItem -Path $pattern -File -ErrorAction SilentlyContinue)
    foreach ($file in $files) {
        $bytes = [System.IO.File]::ReadAllBytes($file.FullName)
        $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
        $text = if ($hasBom) {
            [System.Text.Encoding]::UTF8.GetString($bytes, 3, $bytes.Length - 3)
        } else {
            [System.Text.Encoding]::UTF8.GetString($bytes)
        }

        $ext = $file.Extension.ToLowerInvariant()
        $normalized = $text
        if ($ext -in @('.ps1', '.cmd', '.bat')) {
            $normalized = $text -replace "`r`n", "`n" -replace "`n", "`r`n"
        }

        # .ps1 与 .iss 需要 UTF-8 BOM（PowerShell 5.1 / Inno Setup 靠 BOM 识别 UTF-8）；
        # .bat/.cmd 必须无 BOM（cmd.exe 会把 BOM 当命令内容导致「'﻿@echo' 不是内部或外部命令」）。
        $body = $utf8Bom.GetBytes($normalized)
        if ($ext -in @('.bat', '.cmd')) {
            $newBytes = $body
        } else {
            $preamble = $utf8Bom.GetPreamble()
            $newBytes = New-Object byte[] ($preamble.Length + $body.Length)
            [System.Array]::Copy($preamble, 0, $newBytes, 0, $preamble.Length)
            [System.Array]::Copy($body, 0, $newBytes, $preamble.Length, $body.Length)
        }
        $same = ($bytes.Length -eq $newBytes.Length)
        if ($same) {
            for ($i = 0; $i -lt $bytes.Length; $i++) {
                if ($bytes[$i] -ne $newBytes[$i]) { $same = $false; break }
            }
        }
        if (-not $same) {
            [System.IO.File]::WriteAllBytes($file.FullName, $newBytes)
            $changed += $file.FullName
            Write-Output ("normalized: " + $file.FullName)
        }
    }
}

if ($changed.Count -eq 0) {
    Write-Output 'all files already UTF-8 BOM + CRLF'
} else {
    Write-Output ("total normalized: " + $changed.Count)
}

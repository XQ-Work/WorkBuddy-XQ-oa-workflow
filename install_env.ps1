# One-shot environment setup for the OA workflow.
# ASCII only on purpose: PowerShell 5.1 decodes BOM-less .ps1 as ANSI,
# non-ASCII comments would be garbled.
#
# Usage:
#   src\install_env.ps1                          # interactive, asks for archive path
#   src\install_env.ps1 -ArchivePath D:\Archive  # non-interactive
#   src\install_env.ps1 -SkipPip -SkipNode       # only archive + check
#
# Why a fixed index: on this machine `global.index-url` points to the Tsinghua
# mirror, which answers "no versions" for every package (looks like the package
# does not exist). Direct PyPI works. Override with -Index if needed.

param(
    [string]$Index = "https://pypi.org/simple",
    [string]$ArchivePath = "",
    [switch]$KeepArchive,
    [switch]$SkipPip,
    [switch]$SkipNode
)

$ErrorActionPreference = "Stop"
# 让子进程（python）的 UTF-8 输出在控制台正常显示，否则 env_doctor 的中文全是乱码
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $here
$cfg = Join-Path $here "config.json"

if (-not $SkipPip) {
    Write-Host "=== [1/5] Python packages (index: $Index) ==="
    python -m pip install --index-url $Index --upgrade pip
    python -m pip install --index-url $Index -r (Join-Path $here "requirements.txt")
}

if (-not $SkipNode) {
    Write-Host "=== [2/5] Node.js + docx (needed to render Word) ==="
    $node = Get-Command node -ErrorAction SilentlyContinue
    if ($null -eq $node) {
        Write-Host "  node not found. Install Node LTS, then run: npm install docx --no-save"
    } else {
        Write-Host ("  node " + (node --version))
        Push-Location $here
        try { npm install docx --no-save 2>$null } catch { Write-Host "  npm install skipped" }
        Pop-Location
    }
}

if (-not $SkipPip) {
    Write-Host "=== [3/5] OCR model warm-up (rapidocr) ==="
    python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR(); print('  rapidocr ready')"
}

# ---------------------------------------------------------------------------
# [4/5] 40_归档 junction -> real archive directory
# Stays interactive on purpose: where the real archive lives is a human
# decision (often a dedicated drive). Never guess it - a wrong target silently
# forks the archive while the other copy stays stale.
# ---------------------------------------------------------------------------
Write-Host "=== [4/5] Archive junction ==="
# 中文名不能硬编码：PS 5.1 把 BOM-less .ps1 按 ANSI 解码，中文字面量会变乱码，
# 进而拼出一个乱码名字的目录（2026-11-19 实测踩过，已清理）。
# 从 config.json 读 archive_root_rel（Python 解码 UTF-8 可靠）。
# 用码点传中文：PS 5.1 的管道解码不认 UTF-8，直接 print 中文会变乱码。
$codes = (python -c "import json;d=json.load(open(r'$cfg',encoding='utf-8'));print(','.join(str(ord(c)) for c in d['archive_root_rel']))").Trim()
$archiveName = ($codes.Split(',') | ForEach-Object { [char][int]$_ }) -join ''
if ([string]::IsNullOrWhiteSpace($archiveName)) { $archiveName = "40_archive" }
$link = Join-Path $projectRoot $archiveName
Write-Host "  link path: $link"
$state = "missing"

if (Test-Path $link) {
    $item = Get-Item -LiteralPath $link -Force
    if ($item.LinkType -eq "Junction" -or $item.LinkType -eq "SymbolicLink") {
        $state = "junction"
        $cur = @($item.Target)[0]
        Write-Host "  current target: $cur"
        if ($KeepArchive) {
            Write-Host "  -KeepArchive given, keeping."
        } elseif ([string]::IsNullOrWhiteSpace($ArchivePath)) {
            $ans = Read-Host "  keep this target? [Y/n]"
            if ($ans -match '^[Nn]') { $state = "missing" }
        } else {
            Write-Host "  -ArchivePath given, will re-point."
            $state = "missing"
        }
    } else {
        $state = "plain"
    }
}

if ($state -eq "plain") {
    Write-Host "  ERROR: $archiveName exists but is a PLAIN directory, not a junction."
    Write-Host "  It may hold real archive data. Check its contents first:"
    Write-Host "    Get-ChildItem `"$link`""
    Write-Host "  If it is real data: copy it out, empty the folder, re-run this script."
    Write-Host "  Nothing was changed."
    exit 1
}

if ($state -eq "missing") {
    if ([string]::IsNullOrWhiteSpace($ArchivePath)) {
        Write-Host "  Where should the real archive live?"
        Write-Host "  (a dedicated drive is recommended, e.g. D:\Archive)"
        $ArchivePath = Read-Host "  Archive root path"
    }
    $ArchivePath = $ArchivePath.Trim().TrimEnd('\')
    if ([string]::IsNullOrWhiteSpace($ArchivePath)) {
        Write-Host "  ERROR: empty path."
        exit 1
    }
    if (-not [System.IO.Path]::IsPathRooted($ArchivePath)) {
        Write-Host "  ERROR: need an absolute path like D:\Archive"
        exit 1
    }
    $normLink = $projectRoot.TrimEnd('\').ToLower()
    $normArc = $ArchivePath.TrimEnd('\').ToLower()
    if ($normArc -eq $normLink -or $normArc.StartsWith($normLink + "\")) {
        Write-Host "  ERROR: archive path must be outside the project folder."
        exit 1
    }
    if (-not (Test-Path -LiteralPath $ArchivePath)) {
        try {
            New-Item -ItemType Directory -Path $ArchivePath -Force | Out-Null
            Write-Host "  created: $ArchivePath"
        } catch {
            Write-Host "  ERROR: cannot create $ArchivePath - $($_.Exception.Message)"
            exit 1
        }
    }
    if (Test-Path -LiteralPath $link) {
        $left = @(Get-ChildItem -LiteralPath $link -Force -ErrorAction SilentlyContinue)
        if ($left.Count -gt 0) {
            Write-Host "  ERROR: $link exists and is not empty. Move its contents away first."
            exit 1
        }
        Remove-Item -LiteralPath $link -Force
    }
    cmd /c mklink /J "$link" "$ArchivePath" | Out-Null
    if (-not (Test-Path -LiteralPath $link)) {
        Write-Host "  ERROR: mklink failed."
        exit 1
    }
    Write-Host "  linked: $link -> $ArchivePath"
    if (Test-Path -LiteralPath $cfg) {
        $env:OA_CFG = $cfg
        $env:OA_ARCHIVE_REAL = $ArchivePath
        python -c "import json,os,pathlib; p=pathlib.Path(os.environ['OA_CFG']); d=json.loads(p.read_text(encoding='utf-8')); d['archive_real']=os.environ['OA_ARCHIVE_REAL'].replace(chr(92),'/'); p.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8'); print('  config.archive_real updated')"
    }
} else {
    Write-Host "  kept as is."
}

Write-Host "=== [5/5] Environment check ==="
python (Join-Path $here "tools\env_doctor.py")

Write-Host ""
Write-Host "Manual steps still required on a fresh machine:"
Write-Host "  1. OA credentials in Windows Credential Manager (see docs\facts\14_*.md)"
Write-Host "  2. ego / browser runtime installed and logged in once"
Write-Host "  3. Node LTS if step 2 reported 'node not found'"

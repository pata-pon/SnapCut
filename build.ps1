# Build SnapCut for Windows:
#   dist\SnapCut\SnapCut.exe        one-folder PyInstaller build with ffmpeg + ffprobe bundled
#   dist\SnapCut-portable.zip       the same folder zipped (copy anywhere / USB stick)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "== Generating icon =="
python tools\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "make_icon.py failed" }

Write-Host "== Locating ffmpeg / ffprobe to bundle =="
$ffmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
$ffprobeCmd = Get-Command ffprobe -ErrorAction SilentlyContinue
if (-not $ffmpegCmd -or -not $ffprobeCmd) {
    throw "ffmpeg and ffprobe must be on PATH so they can be bundled. Install FFmpeg (e.g. winget install Gyan.FFmpeg) and rebuild."
}
$ffmpeg = $ffmpegCmd.Source
$ffprobe = $ffprobeCmd.Source
Write-Host "  ffmpeg : $ffmpeg"
Write-Host "  ffprobe: $ffprobe"

Write-Host "== Running PyInstaller =="
# Remove the previous output first (retry briefly: antivirus/indexers can hold fresh files).
$dist = Join-Path $PSScriptRoot "dist\SnapCut"
if (Test-Path $dist) {
    for ($i = 0; $i -lt 6; $i++) {
        try { Remove-Item $dist -Recurse -Force -ErrorAction Stop; break }
        catch { Start-Sleep -Milliseconds 700 }
    }
}
$pyiArgs = @(
    "--noconfirm", "--clean", "--onedir", "--windowed",
    "--name", "SnapCut",
    "--icon", "assets\snapcut.ico",
    "--add-data", "assets\snapcut.png;assets",
    "--add-data", "assets\snapcut.ico;assets",
    "--add-data", "assets\sample.mp4;assets",
    "snapcut_qt.py"
)
python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$dist = Join-Path $PSScriptRoot "dist\SnapCut"
if (-not (Test-Path (Join-Path $dist "SnapCut.exe"))) { throw "Build finished but dist\SnapCut\SnapCut.exe is missing." }

Write-Host "== Bundling ffmpeg / ffprobe next to SnapCut.exe =="
Copy-Item $ffmpeg (Join-Path $dist "ffmpeg.exe") -Force
Copy-Item $ffprobe (Join-Path $dist "ffprobe.exe") -Force
foreach ($doc in "README.md", "LICENSE", "CREDITS.md") {
    if (Test-Path $doc) { Copy-Item $doc (Join-Path $dist $doc) -Force }
}

Write-Host "== Creating portable zip =="
$zip = Join-Path $PSScriptRoot "dist\SnapCut-portable.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $dist "*") -DestinationPath $zip -CompressionLevel Optimal

$total = (Get-ChildItem $dist -Recurse -File | Measure-Object Length -Sum).Sum
$zipSize = (Get-Item $zip).Length
Write-Host ""
Write-Host ("Built: {0}\SnapCut.exe   (folder {1:N1} MB; ffmpeg + ffprobe bundled)" -f $dist, ($total / 1MB))
Write-Host ("Portable zip: {0}  ({1:N1} MB)" -f $zip, ($zipSize / 1MB))
Write-Host "Copy the dist\SnapCut folder (or the zip) anywhere and run SnapCut.exe."

#Requires -Version 7.0
# Optional public SO-101 cache for a fresh checkout. Run at the repository root.
param([Parameter(Mandatory=$true)][string]$Fixture)
$ErrorActionPreference = "Stop"
if (Test-Path -LiteralPath $Fixture) { throw "Use a fresh fixture directory" }
$homeDir = (New-Item -ItemType Directory -Path $Fixture).FullName
$meshDir = (New-Item -ItemType Directory -Path (Join-Path $homeDir "assets")).FullName
$base = "https://raw.githubusercontent.com/TheRobotStudio/SO-ARM100/141aea7bcac2744d92998e30268c413202a56f96/Simulation/SO101"
$inputs = (Get-Content -LiteralPath "artifacts/verification/sdd106/paired.json" -Raw | ConvertFrom-Json).inputs
foreach ($entry in $inputs.PSObject.Properties) {
    if ($entry.Name -eq "occ_i8.bin") { continue }
    if ($entry.Name -notmatch '^[a-z0-9_]+\.(xml|stl)$') { throw "Unexpected input" }
    $mesh = $entry.Name.EndsWith(".stl")
    $target = Join-Path ($mesh ? $meshDir : $homeDir) $entry.Name
    $name = ($mesh ? "assets/" : "") + $entry.Name
    Invoke-WebRequest -Uri "$base/$name" -OutFile $target -TimeoutSec 90 -MaximumRetryCount 2
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $entry.Value) {
        throw "Asset mismatch $name"
    }
}
./scripts/project-python.ps1 -B -m pip install --target (Join-Path $homeDir "lib") --only-binary :all: mujoco==3.17.0 numpy==2.5.5
if ($LASTEXITCODE) { throw "Simulation dependencies unavailable" }

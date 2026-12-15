# PowerShell 7. Recreate only the public, observer-only backdrop. No live robot or ROS connection.
# -PrivateRoot is the private SDD-136 checkout with its archived simulator stage.
# -SceneDir contains the original sdd133-scenarios/ and sdd130-mjcf/ folders.
# Use -Check to verify a fresh render without writing to the site.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PrivateRoot,
    [Parameter(Mandatory)][string]$SceneDir,
    [switch]$Check
)
$ErrorActionPreference='Stop'
$private=(Resolve-Path -LiteralPath $PrivateRoot).Path
$scene=(Resolve-Path -LiteralPath $SceneDir).Path
$public=(Resolve-Path -LiteralPath "$PSScriptRoot/../../site").Path
$offline=(Resolve-Path -LiteralPath "$private/.ci-results/sdd136").Path
$sim=(Resolve-Path -LiteralPath "$offline/xle-20261215-171204-150/sim").Path
$lib=(Resolve-Path -LiteralPath "$offline/lib").Path
$source=(Resolve-Path -LiteralPath "$PSScriptRoot/overhead.py").Path
$base='sha256:9a9e120f7745dc91acc99c09fdd8b89d36dfd15849f164747cdfedc464321fcb'
$digest='c1306130d3e3bd190c3418b24367f4ba4ba7eeb10f2e12f422ae8f76eb3d61e4'
$name='harness-overview.webp'
$options=@()
if($Check){
    $out=$public
    $destination="${out}:/output:ro"
    $options+=@('--check')
}else{
    $out=(New-Item -ItemType Directory -Path "$offline/overhead-$([guid]::NewGuid().ToString('N'))").FullName
    $destination="${out}:/output"
}
docker run --rm --pull never --network none --cpuset-cpus '1,3' --cpus=2 --memory=6g --memory-swap=6g `
    --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=128 `
    -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 -e LP_NUM_THREADS=2 `
    -e MUJOCO_GL=egl -e PYOPENGL_PLATFORM=egl -e LIBGL_ALWAYS_SOFTWARE=1 -e EGL_PLATFORM=surfaceless `
    -v "${lib}:/mj:ro" -v "${sim}:/sim:ro" -v "${source}:/src/overhead.py:ro" `
    -v $destination -v "${scene}:/scene:ro" -w /sim $base `
    bash -ec 'export PYTHONPATH=/mj:/sim:$PYTHONPATH;exec python3 -B /src/overhead.py "$@"' overhead @options
if($LASTEXITCODE -ne 0){throw 'Offline projection failed'}
if((Get-FileHash -LiteralPath "$out/$name").Hash -ne $digest){throw 'Unreviewed backdrop'}
if(!$Check){Copy-Item -LiteralPath "$out/$name" -Destination "$public/$name"}

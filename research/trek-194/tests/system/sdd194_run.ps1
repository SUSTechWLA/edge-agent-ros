#requires -Version 7
# SDD-194. Run exactly one batch, no re-entry, no hardware, no implicit cloud.
param(
    [Parameter(Mandatory)][ValidateSet('A','B','C','D','E','F','G','H','probe', IgnoreCase=$false)][string]$Arm,
    [Parameter(Mandatory)][string]$Network,
    [Parameter(Mandatory)][string]$Image,
    [Parameter(Mandatory)][string]$Folder,
    [string]$KeyFile
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$source = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if ((docker network inspect -f '{{.Internal}}' $Network) -ne 'true') { throw 'internal simulation network required' }
$cloud = $Arm -in 'B','D','E','G','probe'
if ($cloud -and (!$KeyFile -or !(Test-Path -LiteralPath $KeyFile -PathType Leaf))) { throw 'missing secret file' }
if (!$cloud -and $KeyFile) { throw 'offline arm' }
$target = (New-Item -ItemType Directory -Path $Folder).FullName
$common = @('--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
    '--tmpfs','/tmp:size=96m,noexec,nosuid,nodev','--pids-limit','128','-w','/research',
    '-e','PYTHONPATH=/research','--entrypoint','python3',
    '--mount',"type=bind,src=$source,dst=/research,readonly",
    '--mount',"type=bind,src=$target,dst=/out")
$adapter = @('--network',$Network,'--cpus','0.3','--memory','256m','--memory-swap','256m',
    '-e','EDGE_MODEL_LOCAL_URL=http://model:11434')
if ($cloud) {
    $secret = (Resolve-Path -LiteralPath $KeyFile).Path
    if ($secret.StartsWith($source, [StringComparison]::OrdinalIgnoreCase)) { throw 'keep secret outside source' }
    $adapter += @('--mount',"type=bind,src=$secret,dst=/run/secrets/deepseek-api-key,readonly")
}
$id = docker create @common @adapter $Image -B -m tests.system.sdd194_adapter $Arm
try {
    docker start $id | Out-Null
    if ($cloud) { docker network connect bridge $id }
    for ($i=0; $i -lt 30; ++$i) {
        if ((docker logs $id) -contains 'ready') { break }
        if ((docker inspect -f '{{.State.Running}}' $id) -ne 'true') { throw 'adapter exited' }
        Start-Sleep -Milliseconds 500
    }
    if ($i -eq 30) { throw 'adapter unavailable' }
    $net = docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' $id
    $identity = docker inspect -f '{{.Image}}' $id
    [ordered]@{arm=$Arm; image=$identity; networks=$net.Trim().Split(' '); internal=$Network; cloud=$cloud} |
        ConvertTo-Json | Set-Content -Path (Join-Path $target 'environment.json') -Encoding utf8NoBOM
    docker run --rm @common --network "container:$id" --cpus 0.45 --memory 384m --memory-swap 384m $identity -B -m tests.system.sdd194_study $Arm
    if ($LASTEXITCODE -ne 0) { throw 'study failed' }
} finally {
    docker rm -f $id | Out-Null
}

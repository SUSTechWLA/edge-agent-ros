# PowerShell 7. Requires the exact local materials described in Report.md.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SiteRepo,
    [Parameter(Mandatory)][string]$UraRepo,
    [Parameter(Mandatory)][string]$WheelFolder,
    [Parameter(Mandatory)][string]$OpenCode,
    [Parameter(Mandatory)][string]$FreshDirectory,
    [switch]$PrepareOnly
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$root = $PSScriptRoot
$site = (Resolve-Path -LiteralPath $SiteRepo).Path
$ura = (Resolve-Path -LiteralPath $UraRepo).Path
$cache = (Resolve-Path -LiteralPath $WheelFolder).Path
$binary = (Resolve-Path -LiteralPath $OpenCode).Path
$dest = (New-Item -ItemType Directory -Path $FreshDirectory).FullName
$prefix = 'trekextraura-' + [guid]::NewGuid().ToString('N').Substring(0,10)
$image = $prefix + '-agent:1.19.5'
$oldBuilder = $env:DOCKER_BUILDKIT
$cid = $null
Push-Location -LiteralPath $dest
try {
    foreach ($n in @('isolated-cli','build','build/study','build/wheels')) {
        New-Item -ItemType Directory -Path $n | Out-Null
    }
    Set-Content -Path isolated-cli/config.json -Value '{}' -Encoding ascii
    foreach ($line in Get-Content -LiteralPath (Join-Path $root 'freeze.sha256')) {
        $hash, $name = $line -split ' +', 2
        if ((Get-FileHash -LiteralPath (Join-Path $root $name)).Hash -ne $hash) { throw "Source drift in $name" }
    }
    if ((Get-FileHash -LiteralPath $binary).Hash -ne '7DF4E4136301F16589B0F30BF91A61380FCA5F8EF22DD36570F5EBE1D4EC802C') { throw 'OpenCode identity' }
    Copy-Item -LiteralPath $binary -Destination build/opencode
    foreach ($f in 'build/guard','build/Dockerfile') { Copy-Item -LiteralPath (Join-Path $root $f) -Destination $f }
    foreach ($line in Get-Content -LiteralPath (Join-Path $root 'wheels.sha256')) {
        $hash, $file = $line -split ' +', 2
        if ($file -notmatch '^[a-zA-Z0-9_+.-]+\.whl$') { throw 'Wheel filename' }
        $wheel = Join-Path $cache $file
        if ((Get-FileHash -LiteralPath $wheel).Hash -ne $hash) { throw "Wheel identity $file" }
        Copy-Item -LiteralPath $wheel -Destination 'build/wheels'
    }
    git -C $ura archive --format=tar ("--output=" + (Join-Path $dest 'source.tar')) 69707e71365e935971015fe293f43637ddd0a713 -- uni_robot_agent LICENSE
    git -C $site archive --format=tar ("--output=" + (Join-Path $dest 'site.tar')) 2d6646abbf6427b6082d74afa89597ecb35d5827 -- tests/system/tro_native/site.py tests/system/tro_mission/world.py tests/system/sdd155_world.py tests/system/sdd155_extract.py navigation/open_floor/continuation.py navigation/open_floor/journal.py edge_contracts/open_floor.py docs/evidence/sdd155/floors.json
    tar -xf source.tar -C build/study
    tar -xf site.tar -C build/study
    if ($PrepareOnly) { return }
    $env:DOCKER_BUILDKIT = '0'
    docker --config ./isolated-cli volume inspect edge-agent-ros_models --format '{{.Name}}'
    docker --config ./isolated-cli image inspect python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 --format '{{.Id}}'
    docker --config ./isolated-cli build --network=none --memory=1300m --cpu-period=100000 --cpu-quota=100000 --tag $image ./build
    $cid = docker --config ./isolated-cli run -d --label job=trekextraura --pull never --name "$prefix-model" --network none --cpus=1.15 --memory=2600m --gpus 'device=0' --read-only --cap-drop ALL --security-opt=no-new-privileges --pids-limit 192 --tmpfs /tmp:rw,nosuid,nodev,noexec,size=240m -e HOME=/tmp -e OLLAMA_HOST=127.0.0.1:11434 -e OLLAMA_MODELS=/tmp/local -e OLLAMA_CONTEXT_LENGTH=16384 -e OLLAMA_NO_CLOUD=1 -e OLLAMA_NUM_PARALLEL=1 --mount type=volume,source=edge-agent-ros_models,target=/cache,readonly --entrypoint /bin/sh sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592 -c 'mkdir -p /tmp/local/manifests/registry.ollama.ai/library/qwen2.5 && cp /cache/models/manifests/registry.ollama.ai/library/qwen2.5/1.5b /tmp/local/manifests/registry.ollama.ai/library/qwen2.5/1.5b && ln -s /cache/models/blobs /tmp/local/blobs && exec ollama serve'
    if ($cid -notmatch '^[0-9a-f]{64}$') { throw 'Unexpected container identity' }
    $connect = "container:$cid"
    $run = @('--config','./isolated-cli','run','--pull','never','--rm','--label','job=trekextraura','--network',$connect,
        '--read-only','--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=256m','--user','65534:65534','--cap-drop','ALL',
        '--security-opt=no-new-privileges','--pids-limit','160','--name',"$prefix-session",'--cpus=.8','--memory=1350m','-i',$image,'-')
    @'
import json,os,urllib.request as u
assert os.listdir('/sys/class/net')==['lo']
root='http://127.0.0.1:11434'
(m,)=json.load(u.urlopen(root+'/api/tags'))['models']
assert m['digest']=='65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b'
a=json.load(u.urlopen(root+'/api/generate',b'{"model":"qwen2.5:1.5b","stream":false,"keep_alive":"30m"}',timeout=240))
b=json.load(u.urlopen(root+'/v1/chat/completions',b'{"model":"qwen2.5:1.5b","messages":[{"role":"user","content":"ok"}],"temperature":0,"stream":false,"max_tokens":1}',timeout=240))
assert b['usage']['completion_tokens']==1
assert json.load(u.urlopen(root+'/api/ps'))['models'][0]['context_length']==16384
'@ | docker @run
    foreach ($job in @('original','mapped','matrix')) {
        $file = if ($job -eq 'original') { 'original.py' } else { 'trial.py' }
        $phase = if ($job -eq 'matrix') { 'matrix' } else { 'probe' }
        $out = Get-Content -Raw -LiteralPath (Join-Path $root $file) | docker @run $phase
        $rows = @($out | Where-Object { $_.StartsWith('RECORD ') } | ForEach-Object { $_.Substring(7) })
        if ($rows.Count -ne $(if ($job -eq 'matrix') {12} else {1})) { throw "Incomplete $job" }
        [IO.File]::AppendAllText((Join-Path $dest 'records.jsonl'),($rows -join [char]10)+[char]10,$OutputEncoding)
        if ($job -eq 'mapped') {
            $p = $rows[0] | ConvertFrom-Json
            if ($p.errors.Count -or $p.native.error -or $p.native.provider_error -or $p.receipts.Count -ne 1 -or
                $p.receipts[0].position -ne '1' -or $p.receipts[0].command.operation_id -ne 'probe/1' -or
                $p.calls[0].tools[0].function.name -ne 'ura_station' -or
                -not $p.native.binding.($p.calls[0].tools[0].id).acknowledged) { throw 'Mapped control failed' }
        }
    }
}
finally {
    if ($cid -match '^[0-9a-f]{64}$') { docker --config ./isolated-cli rm -f $cid | Out-Null }
    $env:DOCKER_BUILDKIT = $oldBuilder
    Pop-Location
}

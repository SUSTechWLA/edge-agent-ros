# Run from any directory in PowerShell 7. No network, hardware, original volumes or ROS peers.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../../../..')).Path
$image = 'edge-rover-local:sdd077-orin'
$site = Join-Path $repo 'capabilities/hardware-autonomy/hardware-site.yaml'
Push-Location $repo
$oldDomain = $env:EDGE_ROS_DOMAIN_ID
$oldAck = $env:EDGE_HARDWARE_AUTONOMY_ACK
try {
    # Render the documented merge only; no Compose services are started.
    $env:EDGE_ROS_DOMAIN_ID = '61'
    $env:EDGE_HARDWARE_AUTONOMY_ACK = '1'
    $spec = docker compose -f compose.hardware.yaml -f compose/orin-nx-embedded.yaml config --format json | ConvertFrom-Json
    if ($LASTEXITCODE) { throw 'Cannot render deployment' }
    $command = $spec.services.realtime.command | ConvertTo-Json -Compress
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($command))
    $id = docker image inspect $image --format '{{.Id}}'
    if ($LASTEXITCODE) { throw "Missing local acceptance image $image" }
    $probe = docker run --rm --network none --ipc private --cap-drop ALL -e ROS_LOCALHOST_ONLY=1 -e RMW_IMPLEMENTATION=rmw_cyclonedds_cpp `
        -e "SDD077_REVIEW_COMMAND=$encoded" --mount "type=bind,source=$PSScriptRoot,target=/review,readonly" `
        --mount "type=bind,source=$site,target=/etc/edge/hardware-site.yaml,readonly" $image python3 -B /review/stop_probe.py
    if ($LASTEXITCODE) { throw 'Probe failed' }
    $result = $probe | ConvertFrom-Json
    $result.environment | Add-Member NoteProperty image_id $id
    foreach ($entry in $result.environment.embedded_source_sha256.psobject.Properties) {
        $hash = (Get-FileHash (Join-Path $repo "src/edge_gateway/src/$($entry.Name)") -Algorithm SHA256).Hash
        if ($hash -ne $entry.Value) { throw "Source and probe image differ at $($entry.Name)" }
    }
    $result | Add-Member NoteProperty documented_merge ([ordered]@{
        service_count = $spec.services.psobject.Properties.Name.Count
        services = @($spec.services.psobject.Properties.Name | Sort-Object)
        explicit_body_runtime = @($spec.services.realtime.command | Where-Object { $_ -like 'body_runtime:=*' })
        command_remap = @($spec.services.realtime.command | Where-Object { $_ -like '/cmd_vel:=*' })
    })
    $result | ConvertTo-Json -Depth 8 | Set-Content (Join-Path $PSScriptRoot 'results.json') -Encoding utf8NoBOM
} finally {
    $env:EDGE_ROS_DOMAIN_ID = $oldDomain
    $env:EDGE_HARDWARE_AUTONOMY_ACK = $oldAck
    Pop-Location
}

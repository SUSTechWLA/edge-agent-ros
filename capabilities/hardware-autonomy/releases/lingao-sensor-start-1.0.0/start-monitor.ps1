[CmdletBinding()]
param(
    [string]$BoardAddress = '192.168.0.144',
    [switch]$NoBrowser,
    [string]$IdentityFile
)

$ErrorActionPreference = 'Stop'
$exitCode = 1
try {
    if ($BoardAddress -notmatch '^[A-Za-z0-9:][A-Za-z0-9.:-]*$' -or
        [Uri]::CheckHostName($BoardAddress) -eq [UriHostNameType]::Unknown) {
        throw '板端地址须为 IP 地址或主机名。'
    }

    $monitor = [UriBuilder]::new('http', $BoardAddress, 8765, '/')
    $monitor.Fragment = 'monitor'
    $ssh = Get-Command ssh.exe -CommandType Application -ErrorAction Stop
    Write-Host "连接 cas@$BoardAddress，启动传感器并等待板端质量检查。"
    $sshOptions = @('-T', '-o', 'ConnectTimeout=10')
    if ($IdentityFile) {
        if (-not (Test-Path -LiteralPath $IdentityFile -PathType Leaf)) { throw '找不到本机传感器启动专用密钥。' }
        $sshOptions += @('-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-i', $IdentityFile)
    }
    & $ssh.Source @sshOptions "cas@$BoardAddress" '~/.local/bin/edge-sensors'
    if ($LASTEXITCODE -ne 0) {
        $exitCode = $LASTEXITCODE
        throw "SSH 或板端启动命令返回 $exitCode，请查看上方输出。"
    }

    Write-Host "监控页 $($monitor.Uri.AbsoluteUri)"
    if (-not $NoBrowser) {
        Start-Process -FilePath $monitor.Uri.AbsoluteUri
    }
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    if ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
        [void](Read-Host '按 Enter 关闭窗口')
    }
    exit $exitCode
}

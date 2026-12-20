# Apply outbound network isolation rules for local Ollama inference binaries.
# Must be run from an elevated (Administrator) PowerShell session.
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Error "Administrator privileges are required to modify Windows Firewall rules. Right-click PowerShell and choose 'Run as Administrator'."
    exit 1
}

$rules = @(
    @{ Name = "Jarvis-Isolate-1-ollama"; Program = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" },
    @{ Name = "Jarvis-Isolate-2-ollama app"; Program = "$env:LOCALAPPDATA\Programs\Ollama\ollama app.exe" }
)

foreach ($rule in $rules) {
    if (-not (Test-Path $rule.Program)) {
        Write-Warning "Skipping missing binary: $($rule.Program)"
        continue
    }
    netsh advfirewall firewall delete rule name="$($rule.Name)" 2>$null | Out-Null
    netsh advfirewall firewall add rule name="$($rule.Name)" dir=out action=block program="$($rule.Program)" remoteip=0.0.0.0-126.255.255.255,128.0.0.0-255.255.255.255 enable=yes profile=any
}

netsh advfirewall firewall show rule name=all dir=out | Select-String -Pattern "Jarvis-Isolate-" -Context 0,3

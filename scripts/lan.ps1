# Windows 用: スマホからダッシュボードを開けるように、ファイアウォールを「同じネットワークと Tailscale からだけ」許可する(管理者の PowerShell で実行)
#   実行: powershell -ExecutionPolicy Bypass -File .\scripts\lan.ps1        解除: Remove-NetFirewallRule -DisplayName "XBoard LAN"
# 先に .env に DASHBOARD_LAN=1 を書いてください。インターネットからは入れません(ルーターのポート開放はしないこと)
# ※ このファイルは日本語を含むため「UTF-8(BOM付き)」で保存すること
$ErrorActionPreference = "Stop"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "管理者として実行してください(PowerShell を右クリック → 管理者として実行)"; exit 1 }
Remove-NetFirewallRule -DisplayName "XBoard LAN" -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "XBoard LAN" -Direction Inbound -Protocol TCP -LocalPort 8765,8766,8767 `
    -RemoteAddress LocalSubnet,100.64.0.0/10 -Action Allow -Profile Any | Out-Null
Write-Host "許可しました(同じサブネットと Tailscale のIPから、ポート 8765-8767 だけ)"
Write-Host "スマホで開く: http://<ミニPCのTailscaleのIP>:8765   (ミニPCで tailscale ip -4 で分かります)"

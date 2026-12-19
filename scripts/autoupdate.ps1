# Windows 用: 6時間おき(1日4回)に GitHub の更新を確認して、あればボードを更新・再起動するタスクを登録する(管理者権限は不要)
#   登録: powershell -ExecutionPolicy Bypass -File .\scripts\autoupdate.ps1
#   解除: Unregister-ScheduledTask -TaskName XBoardUpdate -Confirm:$false
#   手動で今すぐ: .\.venv\Scripts\python.exe scripts\auto_update.py     ログ: logs\auto_update.log
# ※ このファイルは日本語を含むため「UTF-8(BOM付き)」で保存すること(BOMがないと Windows PowerShell 5.1 で文字化け・構文エラーになる)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$py = Join-Path $root ".venv\Scripts\pythonw.exe"   # pythonw = 黒い窓を出さない
if (-not (Test-Path $py)) { Write-Host "先に .\scripts\setup.ps1 を実行してください"; exit 1 }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Write-Host "git が見つかりません。Git for Windows を入れてください"; exit 1 }
if (-not (Test-Path (Join-Path $root ".git"))) { Write-Host "Git で取得したフォルダではありません(git clone したフォルダで実行してください)"; exit 1 }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$(Join-Path $root 'scripts\auto_update.py')`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 6)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "XBoardUpdate" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "登録しました。6時間おき(1日4回)に更新を確認します(ログ: logs\auto_update.log)"
Write-Host "※ ログインしている間だけ動きます(Xdeck もログイン中の画面で動くため)"

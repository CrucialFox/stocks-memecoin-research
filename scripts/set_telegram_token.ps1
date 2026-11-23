# Asks for your Telegram bot token (typing is hidden) and saves it to .env.
# The token is never printed and .env is git-ignored.
$ErrorActionPreference = "Stop"
$envFile = Join-Path (Split-Path -Parent $PSScriptRoot) ".env"
$secure = Read-Host "Paste your bot token from @BotFather (hidden), then press Enter" -AsSecureString
$token = [System.Net.NetworkCredential]::new("", $secure).Password.Trim()
if ($token -notmatch '^\d+:[A-Za-z0-9_-]{30,}$') {
    Write-Host "That doesn't look like a bot token (expected something like 123456789:AA...). Nothing saved."
    exit 1
}
$lines = @()
if (Test-Path $envFile) { $lines = @(Get-Content $envFile) }
$found = $false
$lines = @($lines | ForEach-Object {
    if ($_ -match '^\s*TELEGRAM_BOT_TOKEN\s*=') { $found = $true; "TELEGRAM_BOT_TOKEN=$token" } else { $_ }
})
if (-not $found) { $lines += "TELEGRAM_BOT_TOKEN=$token" }
[System.IO.File]::WriteAllLines($envFile, [string[]]$lines)   # UTF-8 without BOM
Write-Host "Saved to .env. Now open your bot in Telegram and press Start, then tell Claude 'done'."

# Saves your ElevenLabs API key to greeni\.env (git-ignored) without showing it on screen.
$target = Join-Path (Split-Path $PSScriptRoot -Parent) '.env'
$secure = Read-Host 'Paste your ElevenLabs API key (it will not be shown)' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if (-not $key) { Write-Host 'No key entered; nothing saved.'; exit 1 }
# Keep every other setting in .env; replace only an earlier ElevenLabs key line.
$lines = @()
if (Test-Path $target) { $lines = @(Get-Content -Path $target | Where-Object { $_ -notmatch '^\s*ELEVENLABS_API_KEY\s*=' }) }
$lines += "ELEVENLABS_API_KEY=$key"
[IO.File]::WriteAllLines($target, [string[]]$lines)   # UTF-8 without a BOM, which python-dotenv reads cleanly
Write-Host "Saved to $target"

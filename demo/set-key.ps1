# Saves your ElevenLabs API key to greeni\.env (git-ignored) without showing it on screen.
$target = Join-Path (Split-Path $PSScriptRoot -Parent) '.env'
$secure = Read-Host 'Paste your ElevenLabs API key (it will not be shown)' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if (-not $key) { Write-Host 'No key entered; nothing saved.'; exit 1 }
Set-Content -Path $target -Value "ELEVENLABS_API_KEY=$key" -Encoding ascii
Write-Host "Saved to $target"

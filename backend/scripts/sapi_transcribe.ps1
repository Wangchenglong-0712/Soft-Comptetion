param(
  [Parameter(Mandatory = $true)][string]$InputPath,
  [Parameter(Mandatory = $true)][string]$OutputPath,
  [string]$Culture = "zh-CN"
)
# Local offline speech-to-text helper (Windows built-in System.Speech desktop recognizer).
# Reads a WAV file and writes a UTF-8 JSON payload to OutputPath; never touches the network.
$ErrorActionPreference = "Stop"
$payload = @{ ok = $false; error = "unknown"; engine = "windows-sapi" }
$recognizer = $null
try {
  Add-Type -AssemblyName System.Speech
  $installed = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
  if (-not $installed -or $installed.Count -eq 0) { throw "NO_RECOGNIZER" }
  $pick = $null
  foreach ($item in $installed) {
    if ($item.Culture.Name -ieq $Culture) { $pick = $item; break }
  }
  if (-not $pick) {
    $prefix = ($Culture -split "-")[0]
    foreach ($item in $installed) {
      if ($item.Culture.TwoLetterISOLanguageName -ieq $prefix) { $pick = $item; break }
    }
  }
  if (-not $pick) { $pick = $installed | Select-Object -First 1 }
  $recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine($pick)
  $recognizer.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
  $recognizer.SetInputToWaveFile($InputPath)
  $result = $recognizer.Recognize()
  if ($result -eq $null) {
    $payload = @{
      ok = $true
      text = ""
      confidence = 0
      culture = $pick.Culture.Name
      engine = "windows-sapi"
      reason = "no-speech"
    }
  } else {
    $payload = @{
      ok = $true
      text = $result.Text
      confidence = [Math]::Round([double]$result.Confidence, 4)
      culture = $pick.Culture.Name
      engine = "windows-sapi"
    }
  }
} catch {
  $message = $_.Exception.Message
  if ($message -eq "NO_RECOGNIZER") {
    $payload = @{ ok = $false; error = "NO_RECOGNIZER"; engine = "windows-sapi" }
  } else {
    $payload = @{ ok = $false; error = $message; engine = "windows-sapi" }
  }
} finally {
  if ($recognizer -ne $null) {
    try { $recognizer.Dispose() } catch {}
  }
}
$json = $payload | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($OutputPath, $json, (New-Object System.Text.UTF8Encoding($false)))

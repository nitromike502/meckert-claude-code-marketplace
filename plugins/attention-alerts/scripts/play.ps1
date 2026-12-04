<#
.SYNOPSIS
  Plays one attention-alerts announcement and waits for it to finish.
.DESCRIPTION
  Called by alert.py (WSL) once per queued announcement. Playback is
  synchronous so the caller's queue stays strictly sequential.
  Order: optional ding -> speech WAV, or Windows SAPI speaking -Text when no
  WAV is available (Google TTS failed or is not configured).
.PARAMETER Ding
  Optional path to a WAV played before the speech.
.PARAMETER Wav
  Path to the synthesized speech WAV.
.PARAMETER Text
  Fallback text spoken with Windows SAPI when -Wav is not given.
.PARAMETER Rate
  SAPI speaking rate, -10..10 (0 is normal). Only used with -Text.
#>
param(
    [string]$Ding = "",
    [string]$Wav  = "",
    [string]$Text = "",
    [int]$Rate    = 0
)

$ErrorActionPreference = 'Stop'

function Play-Wav([string]$Path) {
    $player = New-Object System.Media.SoundPlayer $Path
    try { $player.PlaySync() } finally { $player.Dispose() }
}

try {
    if ($Ding -and (Test-Path -LiteralPath $Ding)) { Play-Wav $Ding }

    if ($Wav) {
        Play-Wav $Wav
    }
    elseif ($Text) {
        Add-Type -AssemblyName System.Speech
        $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
        try {
            $synth.Rate = [Math]::Max(-10, [Math]::Min(10, $Rate))
            $synth.Speak($Text)
        } finally { $synth.Dispose() }
    }
}
catch {
    [Console]::Error.WriteLine("play.ps1: $($_.Exception.Message)")
    exit 1
}

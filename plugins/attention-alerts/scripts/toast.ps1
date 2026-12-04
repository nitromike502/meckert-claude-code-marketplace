<#
.SYNOPSIS
  Raises a Windows 11 toast notification.
.DESCRIPTION
  Called by the Claude Code WSL hook (notify-windows.sh).
  Uses the BurntToast module if it is installed; otherwise falls back to the
  built-in Windows Runtime (WinRT) toast APIs so it works with zero dependencies.
.PARAMETER Title
  First line of the toast.
.PARAMETER Body
  Second line of the toast.
.PARAMETER Sound
  Optional BurntToast sound name (e.g. 'Default', 'Reminder', 'SMS').
#>
param(
    [string]$Title = "Claude Code",
    [string]$Body  = "",
    [string]$Sound = ""
)

$ErrorActionPreference = 'Stop'

function Show-WinRTToast {
    param([string]$Title, [string]$Body)

    [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]

    $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
        [Windows.UI.Notifications.ToastTemplateType]::ToastText02)

    $textNodes = $template.GetElementsByTagName('text')
    [void]$textNodes.Item(0).AppendChild($template.CreateTextNode($Title))
    [void]$textNodes.Item(1).AppendChild($template.CreateTextNode($Body))

    # Use the built-in PowerShell AppUserModelID so Windows knows who is toasting.
    $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    $toast = [Windows.UI.Notifications.ToastNotification]::new($template)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
}

try {
    if (Get-Module -ListAvailable -Name BurntToast) {
        Import-Module BurntToast -ErrorAction Stop
        if ($Sound) {
            New-BurntToastNotification -Text $Title, $Body -Sound $Sound
        } else {
            New-BurntToastNotification -Text $Title, $Body
        }
    } else {
        Show-WinRTToast -Title $Title -Body $Body
    }
}
catch {
    # BurntToast failed (or isn't usable) -> try the raw WinRT path before giving up.
    try { Show-WinRTToast -Title $Title -Body $Body }
    catch { exit 1 }
}

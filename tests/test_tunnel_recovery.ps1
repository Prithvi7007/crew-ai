# Native Windows acceptance tests. Only unique disposable tasks are changed.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot '..\deploy\windows\Manage-CrewTunnelRecovery.ps1'
$suffix = [Guid]::NewGuid().ToString('N')
$taskName = 'CREWAI-Test-' + $suffix
$watchdog = 'CREWAI-Watchdog-Test-' + $suffix
$directory = Join-Path $env:TEMP ('crew-ai-recovery-' + $suffix)
function Assert($Condition, $Message) { if (-not $Condition) { throw $Message } }
function OriginalParts {
    [xml]$xml = Export-ScheduledTask -TaskName $taskName
    return ($xml.Task.Actions.OuterXml + $xml.Task.Principals.OuterXml + $xml.Task.Triggers.OuterXml)
}
function Wait-State($Expected, $Seconds = 5) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ([string](Get-ScheduledTask -TaskName $taskName).State -eq $Expected) { return }
        Start-Sleep -Milliseconds 100
    }
    throw ('Disposable task did not enter ' + $Expected)
}
try {
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-NoProfile -NonInteractive -Command "Start-Sleep -Seconds 45"'
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Principal $principal -Trigger $trigger | Out-Null
    $before = OriginalParts
    $original = (Get-ScheduledTask -TaskName $taskName).Settings
    $originalLimit, $originalCount, $originalInterval = $original.ExecutionTimeLimit, $original.RestartCount, $original.RestartInterval
    & $script -Mode Install -TaskName $taskName -WatchdogName $watchdog -InstallDirectory $directory
    $installed = (Get-ScheduledTask -TaskName $taskName).Settings
    Assert ($installed.ExecutionTimeLimit -eq 'PT0S') 'Tunnel still has an execution limit.'
    Assert ($installed.RestartCount -eq 3 -and $installed.RestartInterval -eq 'PT1M') 'Native failure restart missing.'
    Assert ((OriginalParts) -eq $before) 'Installation changed the original action, principal or triggers.'
    Wait-State 'Running'
    $backup = Get-Content (Join-Path $directory 'config.json') -Raw
    & $script -Mode Install -TaskName $taskName -WatchdogName $watchdog -InstallDirectory $directory
    Assert ((Get-Content (Join-Path $directory 'config.json') -Raw) -eq $backup) 'Repeat installation overwrote the original backup.'
    Stop-ScheduledTask -TaskName $taskName
    Wait-State 'Ready'
    # Exercise the registered periodic watchdog, including its actual action and principal.
    Wait-State 'Running' 80
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ([string](Get-ScheduledTask -TaskName $watchdog).State -eq 'Running' -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    $scheduled = Get-ScheduledTaskInfo -TaskName $watchdog
    Assert ($scheduled.LastRunTime -gt (Get-Date).AddMinutes(-2)) 'The registered watchdog never ran.'
    Assert ($scheduled.LastTaskResult -eq 0) 'The registered watchdog action did not complete successfully.'
    $records = Get-Content (Join-Path $directory 'recovery.log') | ForEach-Object { $_ | ConvertFrom-Json }
    Assert (@($records | Where-Object { $_.outcome -eq 'start_requested' }).Count -ge 2) 'The scheduled watchdog did not record stopped-task recovery.'
    Stop-ScheduledTask -TaskName $taskName
    Wait-State 'Ready'
    function global:Start-ScheduledTask { throw 'Simulated start failure' }
    $failed = $false
    try {
        & $script -Mode Check -InstallDirectory $directory
    } catch {
        $failed = $true
    } finally {
        Remove-Item Function:\Start-ScheduledTask
    }
    Assert $failed 'A failed restart was swallowed.'
    $last = Get-Content (Join-Path $directory 'recovery.log') | Select-Object -Last 1 | ConvertFrom-Json
    Assert ($last.outcome -eq 'start_failed' -and $null -ne $last.error_code) 'Failed recovery was not logged.'
    & $script -Mode Check -InstallDirectory $directory
    Wait-State 'Running'
    Stop-ScheduledTask -TaskName $taskName
    Wait-State 'Ready'
    Disable-ScheduledTask -TaskName $taskName | Out-Null
    $disabled = & $script -Mode Check -InstallDirectory $directory | ConvertFrom-Json
    Assert ($disabled.outcome -eq 'disabled_by_user') 'Recovery ignored an explicitly disabled task.'
    Assert ([string](Get-ScheduledTask -TaskName $taskName).State -eq 'Disabled') 'Recovery enabled a disabled task.'
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    & $script -Mode Uninstall -InstallDirectory $directory
    $restored = (Get-ScheduledTask -TaskName $taskName).Settings
    Assert ($restored.ExecutionTimeLimit -eq $originalLimit -and $restored.RestartCount -eq $originalCount -and $restored.RestartInterval -eq $originalInterval) 'Original settings were not restored exactly.'
    Assert ((OriginalParts) -eq $before) 'Uninstall changed the original action, principal or triggers.'
    Assert (-not (Get-ScheduledTask -TaskName $watchdog -ErrorAction SilentlyContinue)) 'Watchdog task was left behind.'
    Write-Output 'PASS: install, preserve configuration, repeat install, stopped-task recovery, disabled-task respect and exact settings restore.'
} finally {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Stop-ScheduledTask -TaskName $watchdog -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $watchdog -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $directory -Recurse -Force -ErrorAction SilentlyContinue
}

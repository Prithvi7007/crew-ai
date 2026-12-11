#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Install', 'Check', 'Uninstall')][string]$Mode = 'Install',
    [string]$TaskName = 'OllamaPersistentTunnel',
    [string]$TaskPath = '\',
    [string]$WatchdogName = 'CrewAiTunnelRecovery',
    [string]$InstallDirectory = (Join-Path $env:LOCALAPPDATA 'CREWAI\TunnelRecovery')
)
$ErrorActionPreference = 'Stop'
$configPath = Join-Path $InstallDirectory 'config.json'

function Get-RecoverySettings($Task) {
    return @{ ExecutionTimeLimit = $Task.Settings.ExecutionTimeLimit;
        RestartCount = $Task.Settings.RestartCount; RestartInterval = $Task.Settings.RestartInterval }
}

function Set-RecoverySettings($Task, $Values) {
    # Update only these settings; never replace the action, principal, credentials or triggers.
    if ($Values.RestartCount -le 0) {
        # CIM updates leave invalid empty RestartOnFailure XML when disabling it.
        # Remove that optional element while preserving the current task definition.
        if ([string]$Task.Principal.LogonType -notin @('Interactive', 'S4U')) {
            throw 'Restoring disabled restart requires the original passwordless user-task logon type.'
        }
        [xml]$xml = Export-ScheduledTask -TaskName $Task.TaskName -TaskPath $Task.TaskPath
        $ns = New-Object Xml.XmlNamespaceManager($xml.NameTable)
        $ns.AddNamespace('t', $xml.DocumentElement.NamespaceURI)
        $settingsNode = $xml.SelectSingleNode('/t:Task/t:Settings', $ns)
        $restart = $settingsNode.SelectSingleNode('t:RestartOnFailure', $ns)
        if ($restart) { $settingsNode.RemoveChild($restart) | Out-Null }
        $limit = $settingsNode.SelectSingleNode('t:ExecutionTimeLimit', $ns)
        if (-not $limit) {
            $limit = $xml.CreateElement('ExecutionTimeLimit', $xml.DocumentElement.NamespaceURI)
            $settingsNode.AppendChild($limit) | Out-Null
        }
        $limit.InnerText = $Values.ExecutionTimeLimit
        Register-ScheduledTask -TaskName $Task.TaskName -TaskPath $Task.TaskPath -Xml $xml.OuterXml -Force | Out-Null
        return
    }
    # A fresh CIM object leaves disabled RestartOnFailure absent from its XML.
    # Setting its Count/Interval to null on an existing object emits invalid XML.
    $settings = New-ScheduledTaskSettingsSet
    foreach ($property in $Task.Settings.CimInstanceProperties) {
        if ($property.Name -in @('RestartCount', 'RestartInterval')) { continue }
        if ($null -eq $settings.CimInstanceProperties[$property.Name]) {
            throw ('Cannot preserve unsupported task setting: ' + $property.Name)
        }
        $settings.CimInstanceProperties[$property.Name].Value = $property.Value
    }
    $settings.ExecutionTimeLimit = $Values.ExecutionTimeLimit
    if ($Values.RestartCount -gt 0) {
        $settings.RestartCount = $Values.RestartCount
        $settings.RestartInterval = $Values.RestartInterval
    }
    Set-ScheduledTask -TaskName $Task.TaskName -TaskPath $Task.TaskPath -Settings $settings | Out-Null
}

function Write-RecoveryLog($Record) {
    $path = Join-Path $InstallDirectory 'recovery.log'
    if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length -gt 1MB) {
        Move-Item -LiteralPath $path -Destination ($path + '.1') -Force
    }
    $Record['time_utc'] = [DateTime]::UtcNow.ToString('o')
    Add-Content -LiteralPath $path -Value ($Record | ConvertTo-Json -Compress) -Encoding UTF8
}

if ($Mode -eq 'Install') {
    $target = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
    if ([string]$target.Principal.LogonType -notin @('Interactive', 'S4U')) {
        throw 'This installer preserves Interactive/S4U user tasks. Other Windows logon types require credential-aware restoration; no task settings were changed.'
    }
    $priorSettings = Get-RecoverySettings $target
    $existingWatchdog = Get-ScheduledTask -TaskName $WatchdogName -TaskPath '\' -ErrorAction SilentlyContinue
    $newConfig = -not (Test-Path -LiteralPath $configPath)
    if ($newConfig -and $existingWatchdog) {
        throw 'The watchdog name already exists without this installation backup. Choose another name.'
    }
    if ($newConfig) {
        New-Item -ItemType Directory -Path $InstallDirectory -Force | Out-Null
        $config = @{ Version = 1; TaskName = $target.TaskName; TaskPath = $target.TaskPath;
            WatchdogName = $WatchdogName; OriginalSettings = $priorSettings }
        $config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $configPath -Encoding UTF8
    } else {
        $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
        if ($config.Version -ne 1 -or $config.TaskName -ne $TaskName -or
            $config.TaskPath -ne $TaskPath -or $config.WatchdogName -ne $WatchdogName) {
            throw 'The installation backup belongs to a different task. Use its original installation directory.'
        }
    }
    try {
        $destination = Join-Path $InstallDirectory 'Manage-CrewTunnelRecovery.ps1'
        if ([IO.Path]::GetFullPath($PSCommandPath) -ne [IO.Path]::GetFullPath($destination)) {
            Copy-Item -LiteralPath $PSCommandPath -Destination $destination -Force
        }
        Set-RecoverySettings $target @{ExecutionTimeLimit = 'PT0S'; RestartCount = 3; RestartInterval = 'PT1M'}
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' +
            $destination + '" -Mode Check -InstallDirectory "' + $InstallDirectory + '"'
        $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments
        $periodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
        $login = New-ScheduledTaskTrigger -AtLogOn -User $user
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 1)
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $WatchdogName -Action $action -Trigger @($periodic, $login) -Settings $settings -Principal $principal -Description 'CREW AI stopped-tunnel recovery' -Force | Out-Null
        Write-RecoveryLog @{outcome = 'installed'; task = $TaskName}
    } catch {
        Set-RecoverySettings (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath) $priorSettings
        if (-not $existingWatchdog) {
            Unregister-ScheduledTask -TaskName $WatchdogName -Confirm:$false -ErrorAction SilentlyContinue
        }
        if ($newConfig) { Remove-Item -LiteralPath $configPath -Force }
        throw
    }
    # Run a first check now, then let the short scheduled checks handle later recovery.
    $Mode = 'Check'
}

$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
if ($config.Version -ne 1) { throw 'Unsupported recovery configuration.' }
$target = Get-ScheduledTask -TaskName $config.TaskName -TaskPath $config.TaskPath

if ($Mode -eq 'Uninstall') {
    if (Get-ScheduledTask -TaskName $config.WatchdogName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $config.WatchdogName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $config.WatchdogName -Confirm:$false
    }
    Set-RecoverySettings $target $config.OriginalSettings
    Copy-Item -LiteralPath $configPath -Destination (Join-Path $InstallDirectory 'last-restored-config.json') -Force
    Remove-Item -LiteralPath $configPath -Force
    Write-RecoveryLog @{outcome = 'restored'; task = $config.TaskName}
    Write-Output 'Recovery removed; the original tunnel task settings were restored.'
    return
}

$before = [string]$target.State
$outcome = 'already_running'
if ($before -eq 'Disabled') {
    $outcome = 'disabled_by_user'
} elseif ($before -eq 'Queued') {
    $outcome = 'already_queued'
} elseif ($before -ne 'Running') {
    try {
        Start-ScheduledTask -TaskName $config.TaskName -TaskPath $config.TaskPath
    } catch {
        Write-RecoveryLog @{outcome = 'start_failed'; previous_state = $before; error_code = $_.Exception.HResult}
        throw
    }
    $outcome = 'start_requested'
}
$localOllama = $false
try {
    $reply = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3
    $localOllama = $null -ne $reply -and ($reply.PSObject.Properties.Name -contains 'models') -and $reply.models -is [array]
} catch {
    # The watchdog restores a stopped tunnel, not the Ollama app or the desktop power state.
}
$info = Get-ScheduledTaskInfo -TaskName $config.TaskName -TaskPath $config.TaskPath
$record = @{outcome = $outcome; previous_state = $before; local_ollama_reachable = $localOllama;
    last_task_result = $info.LastTaskResult}
Write-RecoveryLog $record
$record | ConvertTo-Json -Compress

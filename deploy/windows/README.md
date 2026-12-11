# Windows tunnel recovery

This wraps the existing `OllamaPersistentTunnel` task. Its action, SSH script, credentials, principal and triggers are preserved. Installation keeps unlimited execution, adds three native failure-restart attempts one minute apart, and installs a separate limited-privilege watchdog for the current logged-on user. The watchdog checks once a minute and at login, starts a stopped task, skips running/queued tasks, and respects an explicitly disabled task.

The user's verified starting settings were Running, `ExecutionTimeLimit=PT0S`, `RestartCount=0` and no RestartInterval. An execution-time limit did not explain the observed outage. The original reason the tunnel stopped has not been established.

## Install the reviewed release

Run the checked-out script in Windows PowerShell under the same Windows account that owns the existing task. If Windows marks the downloaded file as coming from the Internet, review it and unblock that specific file before running it. Use an elevated window only if Windows denies access to that existing task.

The installer supports the project's Interactive user task and S4U user tasks. It does not modify tasks registered with a Windows account password: restoring those through XML would require that account credential. SSH credentials and the existing SSH script are never changed. Disabled restart is restored by removing the optional RestartOnFailure XML element; its Count cannot be empty or zero when that element exists.

```powershell
.\deploy\windows\Manage-CrewTunnelRecovery.ps1 -Mode Install
```

Installation runs one check immediately. Later checks run only when that user is logged on. The desktop must stay awake and Ollama must already be running. The script does not change power settings, SSH keys, SSH arguments, remote services or the Ollama installation. Existing SSH keepalive/retry behavior continues to handle broken SSH sessions. This watchdog cannot establish whether a running SSH wrapper is forwarding successfully; the CREW AI health panel checks the upstream API separately.

To pause recovery, disable the original task in Task Scheduler. To resume, enable it. Merely stopping it will allow the watchdog to start it again.

```powershell
.\deploy\windows\Manage-CrewTunnelRecovery.ps1 -Mode Check
.\deploy\windows\Manage-CrewTunnelRecovery.ps1 -Mode Uninstall
```

Configuration backups and rotated recovery logs are kept under `%LOCALAPPDATA%\CREWAI\TunnelRecovery`. Uninstall removes the watchdog and restores exactly the three original settings; it leaves the original tunnel running and keeps the audit files. Repeat installation preserves the original backup. A custom installation directory must be passed again for Check/Uninstall.

## Verification

`tests/test_tunnel_recovery.ps1` creates unique disposable tasks on Windows, exercises install, repeat install, stopped-task recovery, disabled-task handling and restoration, compares the original action/principal/triggers, and removes the disposable tasks. It does not use real SSH keys or connect to the VPS.

Before claiming live recovery: install on the desktop, stop the original task and verify its automatic restart plus the VPS model-list recovery; then verify a network interruption and a desktop restart followed by login. Keep draft/history checks separate from task state. Source CI does not establish these desktop results.

Primary API references: [Task settings](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset), [update settings](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/set-scheduledtask), [triggers](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger).

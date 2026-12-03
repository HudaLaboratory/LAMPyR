# LAMPyR GUI workflow

LAMPyR's GUI is a Textual terminal user interface launched by:

```bat
lampyr go
```

The GUI is implemented in `lampyr/ui/textual_tui/app.py`. It is designed for touch-first operation on rig computers while still supporting mouse/keyboard interaction.

## Startup behavior

When `lampyr go` starts:

1. A `LampyrApp` Textual application is created.
2. A `Lampyr` object is created with custom input/output handlers so blocking prompts and log output can be routed through the TUI.
3. The main screen is pushed.
4. A heartbeat timer is scheduled every 20 minutes.

On Windows only, the CLI wrapper also:

- toggles fullscreen with F11;
- disables Quick Edit mode in the terminal;
- enables terminal mouse input;
- starts an invisible touch-to-mouse bridge unless `--notouchoverlay` is supplied.

```bat
lampyr go --notouchoverlay
```

Use `--notouchoverlay` if the transparent Windows touch bridge interferes with local input handling.

## Main screen

The main screen shows the configured rig name as ASCII art and these buttons:

1. `RUN`
2. `ADVANCED`
3. `CALIBRATE`
4. `SETUP TIMED AUTOMATION` when automated tasks are enabled
5. `RUN AUTOMATION` when automated tasks are enabled
6. `QUIT`

The rig name comes from `config['rig.name']`. If no rig name is configured, the title falls back to `Lampyr`. Automated tasks can be enabled during initial `lampyr configure` setup or later through setting 5 in the configuration menu.

## RUN workflow: normal mouse/paradigm run

Tap `RUN` for the default day-to-day workflow.

1. The GUI opens an ID-entry numpad.
2. Enter the mouse ID and confirm.
3. LAMPyR attempts to load the mouse.
4. If the mouse has an assigned `mouse.paradigm`, the GUI starts that behavior directly.
5. If the mouse does not have an assigned paradigm, the GUI opens the behavior selection screen instead.

Typical use:

```text
RUN → Enter Mouse ID → Run assigned paradigm
```

If the mouse ID cannot be loaded, the app displays an error notification and stays in the GUI.

## ADVANCED workflow: choose a task manually

Tap `ADVANCED` when you want to run a specific task instead of the mouse's assigned paradigm.

1. The GUI opens an ID-entry numpad.
2. Enter the mouse ID and confirm.
3. LAMPyR loads the mouse.
4. The behavior selection screen appears.
5. Pick a task.
6. The task-parameter screen appears.
7. Edit session limits if needed.
8. Tap `RUN`.

Typical use:

```text
ADVANCED → Enter Mouse ID → Select Task → Configure limits → RUN
```

The behavior selector lists imported subclasses of `Task` and excludes the abstract base `Task` itself. It does not list stages or paradigms in this advanced task-selection flow.

## Task parameter screen

Before an advanced task run, the GUI shows editable session parameters. Defaults are:

- `reward_limit = 200`
- `duration_limit = 60`
- `serial_abstention_limit = 15`

Editable parameters:

- Reward Limit
- Duration (min)
- Trial Limit
- Merit Limit
- Demerit Limit
- Participation Limit
- Abstention Limit
- Serial Abstention Limit

Tap a parameter to open the integer numpad. Enter a value and confirm. Entering `-` clears that parameter so it will not be passed as a session override.

When `RUN` is tapped, these values are passed as keyword arguments to `Lampyr.run()` and become `Session` stop conditions.

## Automated task workflow

When automated tasks are enabled, tap `SETUP TIMED AUTOMATION` to configure the rig's single recurring schedule.

1. Select a concrete `AutomationSegment` subclass. No mouse ID is requested.
2. Set the start and end of the daily local-time window using strict 24-hour `HH:MM` values.
3. Tap `SAVE` to persist the complete schedule and reset its previous run marker.

The selector's `None` button clears the configured task. It appears only in scheduling mode. `RETURN TO MAIN` exits without selecting a task, while `BACK` on the time screen returns to task selection without saving.

Both ordinary ranges such as `09:00`–`10:00` and overnight ranges such as `22:00`–`02:00` are supported. An overnight window is associated with the date on which it starts.

Automation subclasses and their jobs must be imported before `Lampyr` builds its behavior registry, normally through the configured plugin folder. The top-level `run_automation.py` example is not automatically imported by `lampyr go`.

The schedule launches at most one automation pass per logical daily window. Job completion/version and daily/interval rules determine which jobs are eligible within that pass; a job's recurrence interval does not independently relaunch the TUI run. The window end currently limits launch eligibility only—it does not stop an ongoing analysis or reservation retry wait.

## RUN AUTOMATION workflow: run immediately

Tap `RUN AUTOMATION`, directly below `SETUP TIMED AUTOMATION`, to open **Select Automation to Run Now**. Select an imported concrete `AutomationSegment` subclass (for example, `TestAutomation`) to start it immediately. No mouse ID, time window, or task-parameter screen is requested. The `None`/clear-schedule option is not shown in this selector.

Immediate launches reuse the hardware-free automation run screen, `AUTOMATION` sentinel mouse, logging, `ABORT`, output publication, and manager-restoration behavior. They do not edit the configured task/times or the schedule's `last_run_window` marker, and can run outside the scheduled window. Active runs/calibration and an already connected rig still block launch.

Job completion/version and daily/interval rules remain in effect: this is **run now**, not **force rerun completed jobs**. On return, the normal heartbeat still runs and may independently launch a due scheduled pass whose window has not yet been attempted.

## Run screen

The run screen is a black log-output screen with one large action button.

During a session, the button is:

```text
ABORT
```

The run thread performs the following steps:

1. Select the run's rig manager: the configured manager for manual runs, or a temporary hardware-free manager for scheduled automation.
2. Load the mouse.
3. Check the selected rig class's configuration and calibration requirements.
4. Connect to that rig.
5. Start the selected behavior/paradigm or automation segment.
6. Stream log output to the screen.

The rig checks use `rig_cls.is_configured(config)` and `rig_cls.is_calibrated(config)`, mirroring the CLI's class-specific readiness checks. For `BanditRig`, calibration includes the five-day freshness requirement. `AutomationRig` has no physical configuration/calibration requirements.

If either check fails, the run screen reports the error and does not start a session.

### Aborting a run

Tap `ABORT` while a session is running to force a `KeyboardInterrupt` into the worker thread. The app also sets an internal `_user_aborted` flag on the `Lampyr` instance so the final stop reasons include user intervention.

After a session ends, the action button changes to a return button:

- `RETURN TO MAIN` for a clean finish.
- `RETURN (session ended with error)` for an error finish.

Returning cancels the post-session animal-left timer. Returning from a manual run also invokes the heartbeat immediately.

### Automation run screen (scheduled and immediate)

A due scheduled segment or a `RUN AUTOMATION` selection opens the shared automation run screen, reusing the normal session log and `ABORT` control. It creates the `AUTOMATION` mouse if necessary and explicitly loads it before every scheduled run, ensuring a previously loaded real mouse cannot receive the automated session.

Before loading that sentinel mouse, the screen installs a temporary `RigManager` selecting `AutomationRig`. It refuses to start if another rig is already connected, and clears the previous session reference so an early startup failure cannot save a prior behavioral session in the automation context. The saved `rig.rig_type`, physical rig configuration, and original manager are not modified.

On completion or abort, the screen closes/saves the automation run and restores the original rig manager before returning to the main screen or invoking its heartbeat. Cleanup/save failures are surfaced as GUI error notifications. Startup errors also produce an error notification. The inherited manual-run completion handler is suppressed, avoiding a second close and the animal-left timer.

Scheduled and immediate automation runs automatically return to the main menu after success, abort, or error. Existing heartbeat calibration priority is unchanged: physical-rig calibration can still delay the scheduled launch. Once launched, the run's own readiness checks and connection use only `AutomationRig`.

### Post-session animal-left alert

When a run finishes, the GUI starts a 30-minute timer. If the user has not returned from the run screen by then, the app sends an urgent notification warning that a mouse may have been left in the rig.

Recipients are active users and supervisors from the shared notification user configuration.

## Calibration workflow

Tap `CALIBRATE` to begin calibration.

1. A yellow confirmation screen appears.
2. Tap `BEGIN CALIBRATION` to proceed, or `CANCEL` to return.
3. The calibration screen opens a log panel.
4. LAMPyR connects to the rig if needed.
5. The calibration routine prompts for weights using the GUI numpad.
6. When calibration completes, `RETURN TO MAIN` appears.

Calibration is the same routine used by:

```bat
lampyr rig calibrate
```

It updates the stored sipper calibration and calibration timestamp on success.

## Heartbeat, calibration, and automated execution

The heartbeat runs at startup, every 20 minutes, and whenever a manual or scheduled run returns to the main menu.

Calibration has priority. If calibration is older than five days and no calibration/run screen is active, the heartbeat pushes the calibration confirmation screen and does not launch automated work.

When calibration is current, the heartbeat launches the configured automated task only when:

- automated tasks are enabled;
- the configured name resolves to a concrete imported `AutomationSegment` subclass;
- both configured times are valid;
- local system time is inside the configured range;
- the app is idle on the main screen; and
- the logical daily window has not already been attempted.

The window identifier is persisted immediately before launch. Consequently, a task is attempted at most once per window even if startup fails. Because periodic checks are 20 minutes apart, use a window wider than 20 minutes if it must be observed reliably.

The heartbeat also touches `heartbeat.file` in the shared mice directory when no session is running. If that file operation fails, the GUI displays an error notification.

## Numpad modal

The GUI uses a touch-friendly numpad modal for:

- mouse IDs;
- integer session parameters;
- floating-point calibration weights; and
- automated-task start and end times.

Modes:

- `id`: digits plus `-`; requires a non-empty string.
- `int`: digits plus optional leading `-`; validates as an integer. A single `-` is used in the task parameter screen to clear a parameter.
- `float`: digits plus decimal point; validates as a float.
- `time`: digits plus `:`; requires a canonical 24-hour `HH:MM` value from `00:00` through `23:59`.

All entries use a confirmation step before submission.

## Output routing

The TUI routes normal LAMPyR text output into screen-specific RichLog widgets.

- Calibration output goes to the calibration log.
- Session output goes to the run log.
- Other screens suppress standard output unless they explicitly install an output handler.

This works through `LampyrApp.set_output()`, which updates the top-level `Lampyr` object and all managers (`rigmanager`, `mousemanager`, `datamanager`, and `notificationmanager`).

## Quitting

Tap `QUIT` on the main screen to exit the app.

Avoid closing the terminal during an active session unless necessary. The run screen's `ABORT` button gives LAMPyR a better chance to record stop reasons, dump segment data, stop rig acquisition, save the session, save the mouse, and send notifications.

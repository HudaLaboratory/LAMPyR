# Automation Rig — Plan & Status

Status: **rig setup refactor complete** — `RigManager` is generic, and both
`NullRig` and `AutomationRig` have manager-level connect/calibrate smoke tests.
The last recorded full-suite result was **146 passing tests**; this is historical,
not a current validation result.

## Validation policy

- **No AI-written tests.** Test authoring is reserved for human contributors.
- AI assistants may inspect code and use agreed manual checks for validation;
  they must not add or rewrite tests.
- Report what was actually checked and any validation limits. Existing test
  coverage or historical results do not establish end-to-end readiness.

---

## Accomplished

### Coordination / locking
- `AbstractService` base class + rig service wiring (`services`, `register_service`,
  `start`/`stop`/`disconnect`).
- `AutomationCoordinationService` (`lampyr/rigs/services.py`) — lease/gate/renewal
  machinery with a shared acquisition gate and background renewal thread.
- `JobReservation` — thin component facade over the coordination service
  (`acquire_colony` / `acquire_session` / `acquire_arbitrary`).
- `SessionJobTracker` — colony discovery + `candidate_sessions(jobs)` filtering
  (version-aware) + `mark_completed(jobid, version, session_id)`.
- `ColonyJobTracker` — `pending_jobs(jobs)` accepts
  `(jobid, version, interval_seconds)` triples; `mark_completed(jobid, version)`
  stores the version and UTC `completed_at` timestamp atomically under
  `AUTOMATION/.runs/colony/<encoded_job_id>.json`.
  - `ColonyJob.interval_seconds = None` (default): once per UTC calendar day.
  - A finite positive interval (seconds): eligible after that duration since
    successful completion. An increased job version makes the job pending again.
  - Missing, malformed, or stale completion markers leave the job pending.
  - `AutomationRig` exposes this component as `rig.colonyjobtracker`.
- `AutomationSegment.request_newjob()` filters completed colony jobs and rechecks
  completion after acquiring their reservation. It yields colony, arbitrary, then
  session job classes while holding the appropriate reservation.
- `AutomationSegment.execute()` instantiates each yielded job with `parent=self`,
  calls its `run()`, and deletes the local instance before advancing. It closes
  the iterator on failure/abort so reservations are released. Completion markers
  are not yet written automatically.

### Config
- `Config` / `ConfigFile` accept `sync=False` (read-only, in-memory).
- `Config.readonly_copy()` for non-syncing snapshots.
- `Config.rigconfig` — live alias for the nested `rig.configuration` dict
  (the home for all rig-specific data).

### Rig model / setup
- `NullRig` (new default rig type) in `lampyr/rigs/abstract.py`.
- `lampyr rig select` (list + choose rig) and `lampyr rig rename`
  (name defaults to the computer hostname).
- Per-rig `CONFIGURATION` / `CALIBRATION` class declarations with
  `is_configured(config)` / `is_calibrated(config)`.
  - `BanditRig`: `handedness` (1 / -1) + `sipper_calib` (`{size, calibrated_at}`)
    with a 5-day freshness window.
- Removed the old flat flags: `rig.configured`, `rig.calibrated`,
  `rig.sipper_calib`, `rig.handedness`, `rig_type_last_load`,
  `rig_type_last_calibration`.
- Calibration moved into `BanditRig.calibrate(_input_func, _output_func)`;
  `RigManager.connect()` no longer assumes a `reward` component;
  `RigManager.calibrate()` is now a thin connect → `rig.calibrate(...)` →
  disconnect wrapper. I/O functions are passed directly, not stored.
- `AutomationRig` is imported for rig discovery. Manager-level smoke tests cover
  discovery, configuration/calibration checks, connect, calibrate, and disconnect
  for both `NullRig` and `AutomationRig`.

---

## Remaining

1. **Finish job data handoff and completion marking**
   - The execution loop runs jobs as child segments, inheriting the automation
     run's mouse/session context. It does not yet load target analysis data;
     session target IDs remain available on the parent as `_mouseid`/`_sessionid`.
   - Define how jobs receive session/colony data and return or persist analysis
     results; call `mark_completed` only after successful execution and result
     persistence.

2. **Finish job-scope semantics**
   - Session jobs have versioned completion markers and reservation filtering.
   - Colony jobs have versioned, daily UTC/interval completion tracking. Wire
     completion marking into successful execution, and decide the wait/retry
     behavior while colony reservations block work. `ColonyLockActive` currently
     propagates to the caller; the iterator does not wait automatically.
   - Arbitrary jobs run once per iterator pass under independent reservations
     keyed by slug/class name, with no completion tracking. They do not exclude
     colony/session work and must not rely on those data-access guarantees.

3. **Exercise the scheduled automation path end to end**
   - Verify the TUI selects the correct rig type and data context for analysis
     jobs, and that failures/aborts do not leave stale reservations or completion
     markers.

---

## Key files
- `lampyr/rigs/abstract.py` — `AbstractHardwareRig`, `AbstractService`, `NullRig`
- `lampyr/rigs/services.py` — `AutomationCoordinationService`, `Lease`
- `lampyr/rigs/automationrig.py` — `AutomationRig`, `JobReservation`,
  `ColonyJobTracker`, `SessionJobTracker`
- `lampyr/rigs/banditrig.py` — `BanditRig` (CONFIGURATION/CALIBRATION, calibrate)
- `lampyr/managers/hardware.py` — `RigManager` (generic connect/calibrate)
- `lampyr/config.py` — `sync=False`, `readonly_copy`, `rigconfig`
- `lampyr/actions.py` — `start_rig`, `configure_rig`, `select_rig`, `rename_rig`
- `lampyr/ui/click_cli/app.py` — `rig select` / `rig rename`
- `lampyr/ui/textual_tui/app.py` — run/calibration/heartbeat checks
- `lampyr/segments/automation.py` — `AutomationSegment` (to finish)

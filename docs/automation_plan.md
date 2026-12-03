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
- `AutomationSegment.request_newjob()` filters completed jobs and rechecks
  completion after acquiring their reservation. It yields initialized colony,
  arbitrary, then session job instances with `parent=self` while holding the
  appropriate reservation.
  - Colony jobs receive a separate `colony` handle using a non-syncing config
    snapshot with failsafe publication disabled, isolating tracker query state.
  - Session jobs receive `source_session`, loaded once under the session lease
    and shared as read-only input across its pending jobs, plus saved provenance
    fields `source_mouse_id` and `source_session_id`.
  - Source-session file access/decoding failures (`OSError`/`ValueError`) log the
    target IDs and error, release the reservation, and skip to the next session
    without marking completion. Unexpected discovery/loading errors and aborts
    still propagate.
  - `job.session` remains the automation recording session. Analysis objects are
    excluded from dumps; the iterator releases input references and reservations
    on completion, close, or initialization/execution failure.
  - `request_newjob(retry_interval=30.0)` catches `ColonyLockActive` internally,
    waits without holding reservations or the coordination gate, and retries
    discovery/completion checks. It remembers yielded colony jobs, arbitrary-job
    attempts, and already claimed sessions so retries do not repeat them.
    The wait exits on coordination shutdown and uses short event waits for
    responsive aborts. Normal exhaustion still ends iteration; idle polling for
    new work is not enabled. No overall run deadline or scheduled-window end is
    enforced during discovery/waiting yet.
- `AutomationSegment.execute()` calls each yielded instance's `run()`, rechecks
  the lease, and marks successful colony/session jobs complete before deleting
  the local instance and advancing. Arbitrary jobs have no completion marker.
  Ordinary exceptions from `job.run()` log the job name and full traceback,
  skip completion marking, and continue to the next job. The failed local
  instance is deleted and the iterator retains ownership of lease cleanup.
  Aborts, lease-check failures, and completion-marker errors still stop the pass
  and close the iterator. Jobs must persist required analysis outputs before
  `run()` returns successfully; the automation recording session is saved
  separately during shutdown.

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

1. **Implement real analysis result persistence**
   - Jobs receive colony/source-session inputs and run as child segments,
     inheriting the automation run's mouse/session context for recording.
   - Implement analysis-specific output persistence inside jobs before successful
     return. Completion marking is automatic after `run()` and a lease check;
     it does not wait for the automation recording session to be saved.

2. **Finish job-scope semantics**
   - Session jobs have versioned completion markers and reservation filtering.
   - Colony jobs have versioned, daily UTC/interval completion tracking and
     automatic completion marking after successful execution. Colony contention
     now waits/retries inside the iterator; manually verify competing workers,
     lock release/expiry, and shutdown/abort while waiting. Add overall deadline
     enforcement, including during retry waits.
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

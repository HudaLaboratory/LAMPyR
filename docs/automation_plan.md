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
  `candidate_session_metadata(jobs)` additionally supplies copied history metadata
  from `colony.sessions().entries()` without loading full session JSON/HDF5 files.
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
  - Colony jobs receive a separate query-based `Colony` handle using a non-syncing
    config snapshot with failsafe publication disabled. Both these handles and
    the tracker's colony use `keep="none"` to avoid retaining source sessions or
    stale mouse histories across discovery passes.
  - Before session reservation/loading, pending session-job classes receive
    independent copies of history metadata through
    `SessionJob.is_valid_session(metadata) -> bool` (default True).
    False skips only that job/session without markers or output cleanup;
    validation exceptions log a traceback and skip it for the pass. Aborts
    propagate. Rejected/error candidates are reconsidered on later runs.
    Metadata includes canonical `mouseid`/`sessionid` and recorded history fields
    such as `rootslug`, `starttime`, `year`/`month`/`day`, and counters when present.
    Nested task/type metadata is not synthesized, nor are current mouse settings
    substituted for missing historical fields. Only actual bool results are valid.
  - Accepted session jobs receive `source_session`, loaded once under the session
    lease and shared as read-only input across its pending jobs, plus saved
    provenance fields `source_mouse_id` and `source_session_id`. Completion is
    rechecked after reservation for only the accepted jobs.
  - Source-session file access/decoding failures (`OSError`/`ValueError`), including
    loaders returning None for skipped files, log the target IDs and error,
    release the reservation, and skip to the next session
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
  - Debug logging traces discovery pass numbers and candidate counts, completion/
    applicability skips, reservation attempts/conflicts/acquisition/release,
    context loading, colony-blocked waits, retry wakeups, shutdown, and exhaustion.
    These use `log_debug()` (displayed with `_verbose=True`); no push notifications
    are generated. The existing throttled colony-wait info message remains.
- `AutomationSegment.execute()` calls each yielded instance's `run()`, rechecks
  the lease, and marks successful colony/session jobs complete before deleting
  the local instance and advancing. Arbitrary jobs have no completion marker.
  Ordinary exceptions from `job.run()` log the job name and full traceback,
  skip completion marking, and continue to the next job. The failed local
  instance is deleted and the iterator retains ownership of lease cleanup.
  Aborts, lease-check failures, and completion-marker errors still stop the pass
  and close the iterator. Colony/session `Job.run()` now publishes managed
  outputs before returning successfully; the automation recording session is
  saved separately during shutdown.

### Job outputs
- Colony/session jobs write files into `self.output_dir`, a temporary local
  `Path` under `<local AppData>/lampyr/automation_tmp/`. This private-backed
  property is not included in segment dumps and is unavailable outside a run.
- `Job.run()` checks the active reservation, removes the selected job's existing
  result directory before execution, and runs the job in a fresh local directory.
  Cleanup is limited to validated job-specific paths; path traversal, reserved
  Windows names, symlinks, and junctions/reparse points are rejected.
- Final destinations, relative to `lampyr.mice_directory`:
  - Colony: `AUTOMATION/lampyr_automatedanalysis/<jobid>/`
  - Session: `<mouseid>/lampyr_automatedanalysis/<source_session_id>/<jobid>/`
- On success, outputs are copied directly from local temporary storage into
  the final target directory, created normally to inherit share permissions.
  No NAS temporary/staging directory or final rename is used. After copying,
  `_lampyr_manifest.json` records job identity/version, source IDs, UTC completion
  time, automation session ID, and the produced file list. This filename is
  reserved. Copying is not atomic: partial files can be visible at the final path.
  Only the tracker's completion marker indicates success, not directory/manifest
  presence.
- The active lease is checked before cleanup and before/after the publication
  copy. Completion marking remains in `AutomationSegment.execute()` and happens
  only after publication and local temporary cleanup succeed. Publication errors
  follow the ordinary job-error policy: log, skip completion, and continue.
- `job.result_dir` is the final target as a JSON-safe string recorded in the run
  session; it is an intended location, not proof of successful publication.
- Normal publication failures/aborts attempt to remove the newly created partial
  target without masking the original error; cleanup failures are logged. If the
  lease is lost, partials are left alone rather than risking another worker's
  outputs. Local temporary storage is cleaned on exit. Crashes or inaccessible
  filesystems can leave partial final directories; the next eligible rerun
  removes its previous output directory before executing. Old staging remnants
  from earlier code are not swept automatically. Deleting old results first means
  a failed rerun does not retain the previous successful result directory.
- Arbitrary jobs keep the normal segment lifecycle without automatic output
  directories/publication. Their output location remains undefined.
- Example jobs in `run_automation.py` explicitly write `result.json` into
  `output_dir` and return the same dict (return values alone are not persisted).
  Both colony examples write a small job-identifying object. The session example
  accepts finite, non-negative history durations <= 2 minutes and writes only
  `{"session_name": "<source_session_id>"}`. Missing, blank, nonnumeric, nonfinite,
  or negative durations return False as ordinary rejections without tracebacks
  or markers. Example versions remain 2; this validation adjustment does not
  invalidate already successful runs.

### Colony analysis interface
- `lampyr.analysis.colony` now contains the query-based implementation formerly
  in `colony2.py`. `from lampyr.analysis import Colony` uses that implementation;
  the package also exports `MouseQuery` and `SessionQuery`.
- `lampyr.analysis.colony2` is a compatibility re-export of the same classes,
  not a second implementation. The legacy mutable `RetreiveSessions`/
  `RetreiveMice`/`focus_mouse` interface has been removed.
- Use `colony.mice().ids()`, `colony.sessions().ids()`,
  `colony.sessions().entries()`, and `colony.load_session(sessionid, mouseid)`.
  Chain query filters instead of setting shared retrieval settings.
- Automation normalizes history entries to include `mouseid` and `sessionid`,
  preserving aliases/other recorded fields for `is_valid_session()`.
- The general Colony default still caches sessions; automation explicitly sets
  `keep="none"` and `skip_bad_sessions=False`. Missing files can still return
  None under the promoted loader's existing behavior, so automation handles both
  None and expected loading exceptions. Unexpected loading exceptions propagate.

### TUI automation runs
- `RUN AUTOMATION` appears below `SETUP TIMED AUTOMATION` when automated tasks are enabled.
  It selects an imported concrete automation and starts immediately without
  editing the schedule or its launch marker. Completion/recurrence filtering is
  unchanged; it is not a force-rerun action. Active runs/calibration or an already
  connected rig block launch. Scheduled and immediate launches share
  `LampyrApp.start_automation_run()` and the same hardware-free run screen.
- `ScheduledRunScreen` prepares a temporary `RigManager` selecting `AutomationRig`
  before loading the `AUTOMATION` sentinel mouse. It does not persist a rig
  selection or connect the configured physical rig, and refuses to replace an
  already connected manager. Manual-run rig preparation remains unchanged.
- Early startup failures cannot save an old behavioral session: the previous
  session reference is cleared before installing the automation manager.
- Completion/abort closes and saves automation, then restores the original
  manager before returning to MainScreen and running its heartbeat. Cleanup/save
  errors are reported; the inherited manual completion handler/timer is suppressed.
- Existing heartbeat calibration priority is preserved. Only imported concrete
  automation subclasses are selectable. A schedule launches at most one pass per
  daily window; job recurrence controls eligibility, not additional launches.
  Deadline enforcement remains on hold, so a run/retry can outlast the window.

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

1. **Implement real analysis jobs**
   - Jobs receive colony/source-session inputs and run as child segments,
     inheriting the automation run's mouse/session context for recording.
   - Replace dummy jobs with analyses that write their outputs into
     `self.output_dir`. Managed publication and completion ordering are now wired;
     manually verify reruns, replacement, publication failures, and cleanup.

2. **Finish job-scope semantics**
   - Session jobs have versioned completion markers and reservation filtering.
   - Colony jobs have versioned, daily UTC/interval completion tracking and
     automatic completion marking after successful execution. Colony contention
     now waits/retries inside the iterator; manually verify competing workers,
     lock release/expiry, and shutdown/abort while waiting. Overall deadline
     enforcement, including during retry waits, is on hold.
   - Arbitrary jobs run once per iterator pass under independent reservations
     keyed by slug/class name, with no completion tracking. They do not exclude
     colony/session work and must not rely on those data-access guarantees.

3. **Manually verify the scheduled automation path end to end**
   - Runtime AutomationRig selection and manager restoration are implemented;
     verify scheduled launch, sentinel/source data context, return to physical
     manual runs/calibration, and cleanup/save failures in the actual TUI.
   - Verify failures/aborts do not leave stale reservations or false completion
     markers. No AI-written tests are added.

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

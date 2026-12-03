# -*- coding: utf-8 -*-
"""
Created on Thu Oct 1 17:31:16 2026

@author: mm4114
"""
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path, PureWindowsPath
import shutil
import stat
import tempfile
import traceback
from lampyr.primatives import Session
from lampyr.segments.abstract import Segment
from lampyr.rigs.services import ColonyLockActive
from abc import abstractmethod

@dataclass
class AutomationSegment(Segment):
    """
    Base class for Automation segments.

    Used to execute arbitrary code in an automated fashion. Intended to be 
    used with the lampyr go GUI and for processing intensive post-facto 
    session analysis.
    """
    joblist : tuple = None
    _colonyjobs: tuple = field(default=(), init=False, repr=False)
    _sessionjobs: tuple = field(default=(), init=False, repr=False)
    _arbitraryjobs: tuple = field(default=(), init=False, repr=False)
    _joblease: object = field(default=None, init=False, repr=False)
    _mouseid: str = field(default=None, init=False, repr=False)
    _sessionid: str = field(default=None, init=False, repr=False)

    def _configure(self):
        """Extend base dump configuration to represent job classes as a string."""
        super()._configure()
        self._dump_reducetorepresentations += ['joblist']

    def execute(self):
        self.log_notice('Classifying Jobs')
        self.classify_jobs()
        self.log_notice(f'Jobs are {self._colonyjobs}')
        self.log_info(f'Session jobs are {self._sessionjobs}')
        self.log_info(f'Arbitrary jobs are {self._arbitraryjobs}')

        with closing(self.request_newjob()) as jobs:
            for job in jobs:
                try:
                    if self._joblease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    self.log_notice(f'Running job {job.name}')
                    try:
                        job.run()
                    except Exception:
                        self.log_error(
                            f'Job {job.name} failed; skipping completion and '
                            f'continuing to the next job.\n{traceback.format_exc()}')
                        continue
                    if self._joblease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    # Match the class-level identity used during discovery.
                    job_class = type(job)
                    jobid = job_class.slug or job_class.__name__
                    if isinstance(job, ColonyJob):
                        self.rig.colonyjobtracker.mark_completed(jobid, job_class.version)
                    elif isinstance(job, SessionJob):
                        self.rig.sessionjobtracker.mark_completed(
                            jobid, job_class.version, job.source_session_id)
                finally:
                    del job

    def request_newjob(self, retry_interval=30.0):
        """Yield initialized jobs, waiting and retrying when colony work blocks us.

        Colony jobs are attempted first, then arbitrary jobs, then session jobs.
        An active colony reservation, including one appearing during session
        acquisition, pauses discovery for retry_interval seconds (default 30).
        Retries recheck availability/completion without repeating yielded colony
        jobs, arbitrary-job attempts, or already claimed sessions in this iterator.
        Waiting holds no reservation or coordination gate, responds to aborts,
        and ends iteration if coordination shuts down. Ordinary exhaustion still
        ends iteration; this is not continuous polling for new work. No overall
        run deadline or scheduled-window end is enforced here yet.
        Colony jobs are filtered by version and daily UTC/interval completion;
        completion is rechecked after acquiring each reservation. Arbitrary jobs
        are attempted once per pass with independent reservations by slug/class
        name and no completion tracking. Session jobs are filtered by recorded
        version and their is_valid_session() metadata check before reservation or
        source loading; rejections are not recorded. Accepted jobs share one lease
        and loaded source session for the whole session. Colony jobs receive a separate Colony handle; arbitrary jobs
        have no automatic analysis input. All jobs inherit the automation run's
        recording session through parent=self, not the historical source session.
        Source-session file access/decoding failures are logged and skipped,
        leaving completion markers unchanged so a later pass can retry.
        Close the iterator explicitly if stopping early to release its lease and
        input references. Execution and completion marking belong to the caller.
        """
        if (type(retry_interval) not in (int, float)
                or not math.isfinite(retry_interval) or retry_interval <= 0):
            raise ValueError("retry_interval must be a finite positive number")
        self.classify_jobs()
        self.log_debug(
            f'Starting job discovery: {len(self._colonyjobs)} colony, '
            f'{len(self._arbitraryjobs)} arbitrary, {len(self._sessionjobs)} session jobs; '
            f'retry interval {retry_interval:g} seconds')
        yielded_colonyjobs = set()
        attempted_arbitraryjobs = set()
        visited_sessions = set()
        pass_number = 0
        while True:
            pass_number += 1
            self.log_debug(f'Starting job discovery pass {pass_number}')
            try:
                yield from self._request_newjob_pass(
                    yielded_colonyjobs, attempted_arbitraryjobs, visited_sessions)
                self.log_debug('Job discovery exhausted: no more available jobs in this iterator')
                return
            except ColonyLockActive as error:
                # The pass has unwound its reservation cleanup before waiting.
                self.log_debug(
                    f'Job discovery blocked by a colony reservation ({error}); '
                    f'waiting {retry_interval:g} seconds without holding reservations')
                self.log_info(
                    f'Colony reservation active; retrying work discovery in '
                    f'{retry_interval:g} seconds.', delay=60)
                if not self.rig.jobreservation.wait_for_retry(retry_interval):
                    self.log_debug('Job discovery stopped: coordination shut down during retry wait')
                    return
                self.log_debug('Retry wait finished; checking job availability again')

    def _request_newjob_pass(self, yielded_colonyjobs, attempted_arbitraryjobs,
                             visited_sessions):
        """Discover one pass; signal colony contention to the outer retry loop."""
        if not self._colonyjobs and not self._sessionjobs and not self._arbitraryjobs:
            self.log_debug('No jobs configured; ending discovery')
            return
        reservations = self.rig.jobreservation

        if self._colonyjobs:
            colony_tracker = self.rig.colonyjobtracker
            colony_jobs = [(job.slug or job.__name__, job.version, job.interval_seconds)
                           for job in self._colonyjobs]
            self.log_debug(f'Checking completion and recurrence for {len(colony_jobs)} colony jobs')
            pending = colony_tracker.pending_jobs(colony_jobs)
            self.log_debug(f'Found {len(pending)} pending colony jobs')
            for job_class, identity in zip(self._colonyjobs, colony_jobs):
                if job_class in yielded_colonyjobs:
                    self.log_debug(f'Skipping colony job {identity[0]}: already yielded in this iterator')
                    continue
                if identity not in pending:
                    self.log_debug(f'Skipping colony job {identity[0]}: completion is still current')
                    continue
                self.log_debug(f'Attempting colony reservation for job {identity[0]}')
                try:
                    lease = reservations.acquire_colony(identity[0])
                except FileExistsError as error:
                    self.log_debug(f'Colony reservation unavailable for job {identity[0]}: {error}')
                    continue
                self._joblease = lease
                colony = None
                try:
                    self.log_debug(f'Acquired colony reservation for job {identity[0]}')
                    # Another worker may have completed this job since discovery.
                    if not colony_tracker.pending_jobs([identity]):
                        self.log_debug(f'Skipping colony job {identity[0]}: completed since discovery')
                        continue
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    self.log_debug(f'Loading colony context for job {identity[0]}')
                    colony = self._load_colony()
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    yielded_colonyjobs.add(job_class)
                    self.log_debug(f'Preparing colony job {identity[0]} for execution')
                    yield job_class(parent=self, colony=colony)
                finally:
                    colony = None
                    self._joblease = None
                    reservations.release_file(lease)
                    self.log_debug(f'Released colony reservation for job {identity[0]}')

        for job_class in self._arbitraryjobs:
            jobid = job_class.slug or job_class.__name__
            if job_class in attempted_arbitraryjobs:
                self.log_debug(f'Skipping arbitrary job {jobid}: already attempted in this iterator')
                continue
            attempted_arbitraryjobs.add(job_class)
            self.log_debug(f'Attempting arbitrary reservation for job {jobid}')
            try:
                lease = reservations.acquire_arbitrary(jobid)
            except FileExistsError as error:
                self.log_debug(f'Arbitrary reservation unavailable for job {jobid}: {error}')
                continue
            self._joblease = lease
            try:
                self.log_debug(f'Acquired arbitrary reservation for job {jobid}')
                if lease.lost:
                    raise RuntimeError("Automation job reservation was lost")
                self.log_debug(f'Preparing arbitrary job {jobid} for execution')
                yield job_class(parent=self)
            finally:
                self._joblease = None
                reservations.release_file(lease)
                self.log_debug(f'Released arbitrary reservation for job {jobid}')

        self.log_debug('Checking for colony reservations before session discovery')
        reservations.raise_if_colony_locked()
        if not self._sessionjobs:
            self.log_debug('No session jobs configured; discovery pass finished')
            return
        tracker = self.rig.sessionjobtracker
        jobs = [(job.slug or job.__name__, job.version) for job in self._sessionjobs]
        self.log_debug(f'Scanning session history for {len(jobs)} session jobs needing work')
        candidates = tracker.candidate_session_metadata(jobs)
        self.log_debug(f'Found {len(candidates)} candidate sessions with pending jobs')
        for mouse_id, session_id, metadata in candidates:
            if (mouse_id, session_id) in visited_sessions:
                self.log_debug(f'Skipping session {mouse_id}/{session_id}: already handled in this iterator')
                continue
            pending = tracker.pending_jobs(jobs, session_id)
            self.log_debug(
                f'Checking applicability for {mouse_id}/{session_id}: '
                f'{len(pending)} pending session jobs')
            applicable_jobs = []
            for job_class, identity in zip(self._sessionjobs, jobs):
                if identity not in pending:
                    self.log_debug(
                        f'Skipping job {identity[0]} for {mouse_id}/{session_id}: already completed')
                    continue
                self.log_debug(f'Validating metadata for job {identity[0]} on {mouse_id}/{session_id}')
                try:
                    valid = job_class.is_valid_session(deepcopy(metadata))
                    if not isinstance(valid, bool):
                        raise TypeError('is_valid_session() must return True or False')
                except Exception:
                    self.log_error(
                        f'Session validation failed for job {identity[0]} on '
                        f'{mouse_id}/{session_id}; skipping this job for this pass.\n'
                        f'{traceback.format_exc()}')
                    continue
                if valid:
                    self.log_debug(f'Job {identity[0]} accepts session {mouse_id}/{session_id}')
                    applicable_jobs.append((job_class, identity))
                else:
                    self.log_debug(
                        f'Skipping job {identity[0]} for {mouse_id}/{session_id}: '
                        f'session metadata rejected')
            if not applicable_jobs:
                self.log_debug(f'No applicable pending jobs for session {mouse_id}/{session_id}')
                visited_sessions.add((mouse_id, session_id))
                continue
            self.log_debug(f'Attempting session reservation for {mouse_id}/{session_id}')
            try:
                lease = reservations.acquire_session(session_id)
            except ColonyLockActive:
                self.log_debug(f'Colony reservation blocked session acquisition for {mouse_id}/{session_id}')
                raise
            except FileExistsError as error:
                self.log_debug(f'Session reservation unavailable for {mouse_id}/{session_id}: {error}')
                continue
            visited_sessions.add((mouse_id, session_id))
            self._joblease = lease
            self._mouseid, self._sessionid = mouse_id, session_id
            source_session = None
            try:
                self.log_debug(f'Acquired session reservation for {mouse_id}/{session_id}')
                # Recheck after locking: another worker may have finished
                # these jobs since candidate discovery.
                pending = tracker.pending_jobs(
                    [identity for _, identity in applicable_jobs], session_id)
                if not pending:
                    self.log_debug(f'Session {mouse_id}/{session_id} was completed since discovery')
                    continue
                self.log_debug(
                    f'{len(pending)} jobs still pending after reserving {mouse_id}/{session_id}')
                if lease.lost:
                    raise RuntimeError("Automation job reservation was lost")
                self.log_debug(f'Loading source session {mouse_id}/{session_id}')
                try:
                    source_session = tracker.colony.load_session(session_id, mouse_id)
                except (OSError, ValueError) as error:
                    self.log_warning(
                        f'Skipping session {mouse_id}/{session_id}: '
                        f'unable to load source files ({type(error).__name__}: {error})')
                    continue
                if source_session is None:
                    reason = 'colony loader returned no session'
                    skipped = tracker.colony.skipped_sessions
                    if (skipped and skipped[-1].get('mouseid') == mouse_id
                            and skipped[-1].get('sessionid') == session_id):
                        # Keep the diagnostic in the log, not retained traceback frames.
                        reason = str(skipped.pop()['error'])
                    self.log_warning(
                        f'Skipping session {mouse_id}/{session_id}: '
                        f'unable to load source files ({reason})')
                    continue
                for job_class, identity in applicable_jobs:
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    if identity in pending:
                        self.log_debug(f'Preparing session job {identity[0]} for {mouse_id}/{session_id}')
                        yield job_class(
                            parent=self,
                            source_session=source_session,
                            source_mouse_id=mouse_id,
                            source_session_id=session_id,
                        )
            finally:
                source_session = None
                self._joblease = None
                self._mouseid = self._sessionid = None
                reservations.release_file(lease)
                self.log_debug(f'Released session reservation for {mouse_id}/{session_id}')
        self.log_debug('Session candidate scan finished')

    def _load_colony(self):
        """Create an analysis handle without sharing the tracker's query state."""
        from lampyr.analysis.colony import Colony

        config = self.rig.config.readonly_copy()
        # Analysis initialization must not publish queued acquisition sessions.
        config.set('lampyr.enable_saveload_failsafe', False)
        return Colony(config=config, keep='none', skip_bad_sessions=False)

    def classify_jobs(self):
        """Store job classes by scope, preserving order within each category."""
        groups = {scope: [] for scope in (ColonyJob, SessionJob, ArbitraryJob)}
        for job in self.joblist or ():
            matches = [scope for scope in groups
                       if isinstance(job, type) and issubclass(job, scope)]
            if len(matches) != 1:
                raise TypeError(f"{job!r} must belong to exactly one job category")
            groups[matches[0]].append(job)

        self._colonyjobs, self._sessionjobs, self._arbitraryjobs = (
            tuple(jobs) for jobs in groups.values()
        )

@dataclass
class Job(Segment):
    """Base class for jobs, with managed outputs for colony/session scopes.

    Write files into output_dir during execute(). run() removes previous results,
    runs locally, then copies directly to the final directory before returning.
    Automation marks completion afterward; its recording session is saved later.
    Arbitrary jobs retain the normal Segment lifecycle without managed outputs.
    """
    slug : str = None
    version : str = None
    result_dir: str = field(default=None, init=False)
    _output_dir: Path = field(default=None, init=False, repr=False)

    @property
    def output_dir(self):
        """Local temporary Path, available only during a managed job run."""
        if self._output_dir is None:
            raise RuntimeError("output_dir is only available during a managed job run")
        return self._output_dir

    def run(self):
        # Reject repeat execution before any destructive output cleanup.
        if self._frozen:
            raise RuntimeError('Running a segment twice is forbidden')
        target = self._result_target()
        if target is None:
            return super().run()

        self._require_output_lease()
        self.result_dir = str(target)
        local_root = Path(self.rig.config._APP_DATA_DIR) / 'automation_tmp'
        local_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='job-', dir=local_root) as temporary:
            self._output_dir = Path(temporary)
            try:
                self._require_output_lease()
                if target.exists():
                    if not target.is_dir():
                        raise NotADirectoryError(f'Job output target is not a directory: {target}')
                    self.log_notice(f'Removing previous job outputs: {target}')
                    shutil.rmtree(target)
                self._require_output_lease()
                super().run()
                self._publish_outputs(target)
            finally:
                self._output_dir = None

    def _result_target(self):
        """Return the final directory, or None for unmanaged output scopes."""
        return None

    def _job_result_directory(self, mouse_id, session_id=None):
        """Build a narrowly scoped target safe for recursive rerun cleanup."""
        jobid = type(self).slug or type(self).__name__
        identifiers = [mouse_id, jobid]
        if session_id is not None:
            identifiers.append(session_id)
        for value in identifiers:
            if (not isinstance(value, str) or not value or value in ('.', '..')
                    or any(char in value for char in '<>:"/\\|?*')
                    or any(ord(char) < 32 for char in value)
                    or value.endswith((' ', '.')) or PureWindowsPath(value).is_reserved()):
                raise ValueError(f'Invalid job output path component: {value!r}')

        data_dir = self.rig.config.get('lampyr.mice_directory')
        if not data_dir:
            raise ValueError('lampyr.mice_directory is required for job outputs')
        root = Path(data_dir).resolve()
        parts = [mouse_id, 'lampyr_automatedanalysis']
        if session_id is not None:
            parts.append(session_id)
        parts.append(jobid)
        target = root
        for part in parts:
            target = target / part
            # Never follow links/junctions into another job's files for cleanup.
            try:
                info = target.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0)
                    & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                raise ValueError(f'Job output paths cannot contain links: {target}')
        return target

    def _require_output_lease(self):
        lease = getattr(self.parent, '_joblease', None)
        if lease is None or lease.lost:
            raise RuntimeError('A valid automation reservation is required for job outputs')

    def _publish_outputs(self, target):
        """Copy local outputs directly; completion markers, not presence, mean success."""
        self._require_output_lease()
        manifest_name = '_lampyr_manifest.json'
        if (self.output_dir / manifest_name).exists():
            raise ValueError(f'{manifest_name} is reserved for output publication metadata')
        target.parent.mkdir(parents=True, exist_ok=True)
        self._require_output_lease()
        # Create normally to inherit share permissions. Never clean up a target
        # that already existed unexpectedly instead of being created by us.
        target.mkdir()
        try:
            self.log_debug(f'Copying local job outputs directly to {target}')
            shutil.copytree(self.output_dir, target, dirs_exist_ok=True)
            self._require_output_lease()
            manifest = {
                'jobid': type(self).slug or type(self).__name__,
                'version': type(self).version,
                'job_class': type(self).__name__,
                'automation_session_id': self.session.uniquesessionid,
                'source_mouse_id': getattr(self, 'source_mouse_id', None),
                'source_session_id': getattr(self, 'source_session_id', None),
                'completed_at': datetime.now(timezone.utc).isoformat(),
                'files': sorted(path.relative_to(target).as_posix()
                                for path in target.rglob('*') if path.is_file()),
            }
            (target / manifest_name).write_text(
                json.dumps(manifest, indent=2), encoding='utf-8')
            self._require_output_lease()
        except BaseException:
            # Cleanup must not hide the publication error or abort. On lease
            # loss, leave partials rather than deleting a newer worker's files.
            lease = getattr(self.parent, '_joblease', None)
            if lease is not None and not lease.lost:
                try:
                    shutil.rmtree(target)
                except FileNotFoundError:
                    pass
                except OSError as cleanup_error:
                    self.log_warning(
                        f'Could not remove partial job outputs at {target}: {cleanup_error}. '
                        f'They will be removed on the next eligible rerun.')
            else:
                self.log_warning(
                    f'Leaving partial job outputs at {target}: reservation is no longer valid')
            raise
    
@dataclass
class ColonyJob(Job):
    """Colony-wide job, eligible once per UTC calendar day by default.

    Set interval_seconds to a finite positive duration to use elapsed time
    since successful completion instead (e.g. 3600 for hourly recurrence).
    Increment version to invalidate completion regardless of the schedule.
    colony is the analysis input; session remains the automation recording.
    """
    interval_seconds: float | None = None
    colony: object = field(default=None, repr=False)

    def _configure(self):
        super()._configure()
        self._dump_exclusions += ['colony']

    def _result_target(self):
        return self._job_result_directory('AUTOMATION')

@dataclass
class SessionJob(Job):
    """Analyze source_session while recording execution in the inherited session.

    Treat source_session as read-only: pending jobs for the same target share
    that object. Source IDs are saved as provenance; source_session is not.
    """
    source_session: Session = field(default=None, repr=False)
    source_mouse_id: str = None
    source_session_id: str = None

    @classmethod
    def is_valid_session(cls, metadata: dict) -> bool:
        """Accept/reject copied history metadata before reservation or loading.

        Return True to run or False to skip without changing completion markers.
        The dict includes mouseid/sessionid plus recorded history fields such as
        rootslug, starttime, year/month/day, and counters when present. Missing
        metadata must not be inferred from current mouse settings. Exceptions are logged
        and skip only this job/session for the pass; aborts still propagate.
        """
        return True

    def _configure(self):
        super()._configure()
        self._dump_exclusions += ['source_session']

    def _result_target(self):
        if self.source_session_id is None:
            raise ValueError('Session job outputs require a source_session_id')
        return self._job_result_directory(self.source_mouse_id, self.source_session_id)

@dataclass
class ArbitraryJob(Job):
    """Once-per-pass job with an independent reservation by slug/class name.

    There is no durable completion tracking or exclusion against colony/session
    jobs. Do not use this scope for work requiring those data-access guarantees.
    Managed output_dir/publication is not defined for this scope.
    """
    pass
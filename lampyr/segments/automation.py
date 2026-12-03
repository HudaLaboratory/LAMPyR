# -*- coding: utf-8 -*-
"""
Created on Thu Oct 1 17:31:16 2026

@author: mm4114
"""
from contextlib import closing
from dataclasses import dataclass, field
import math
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
        version and share one lease and loaded source session for the whole
        session. Colony jobs receive a separate Colony handle; arbitrary jobs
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
        yielded_colonyjobs = set()
        attempted_arbitraryjobs = set()
        visited_sessions = set()
        while True:
            try:
                yield from self._request_newjob_pass(
                    yielded_colonyjobs, attempted_arbitraryjobs, visited_sessions)
                return
            except ColonyLockActive:
                # The pass has unwound its reservation cleanup before waiting.
                self.log_info(
                    f'Colony reservation active; retrying work discovery in '
                    f'{retry_interval:g} seconds.', delay=60)
                if not self.rig.jobreservation.wait_for_retry(retry_interval):
                    return

    def _request_newjob_pass(self, yielded_colonyjobs, attempted_arbitraryjobs,
                             visited_sessions):
        """Discover one pass; signal colony contention to the outer retry loop."""
        if not self._colonyjobs and not self._sessionjobs and not self._arbitraryjobs:
            return
        reservations = self.rig.jobreservation

        if self._colonyjobs:
            colony_tracker = self.rig.colonyjobtracker
            colony_jobs = [(job.slug or job.__name__, job.version, job.interval_seconds)
                           for job in self._colonyjobs]
            pending = colony_tracker.pending_jobs(colony_jobs)
            for job_class, identity in zip(self._colonyjobs, colony_jobs):
                if job_class in yielded_colonyjobs or identity not in pending:
                    continue
                try:
                    lease = reservations.acquire_colony(identity[0])
                except FileExistsError:
                    continue
                self._joblease = lease
                colony = None
                try:
                    # Another worker may have completed this job since discovery.
                    if not colony_tracker.pending_jobs([identity]):
                        continue
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    colony = self._load_colony()
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    yielded_colonyjobs.add(job_class)
                    yield job_class(parent=self, colony=colony)
                finally:
                    colony = None
                    self._joblease = None
                    reservations.release_file(lease)

        for job_class in self._arbitraryjobs:
            if job_class in attempted_arbitraryjobs:
                continue
            attempted_arbitraryjobs.add(job_class)
            try:
                lease = reservations.acquire_arbitrary(job_class.slug or job_class.__name__)
            except FileExistsError:
                continue
            self._joblease = lease
            try:
                if lease.lost:
                    raise RuntimeError("Automation job reservation was lost")
                yield job_class(parent=self)
            finally:
                self._joblease = None
                reservations.release_file(lease)

        reservations.raise_if_colony_locked()
        if not self._sessionjobs:
            return
        tracker = self.rig.sessionjobtracker
        jobs = [(job.slug or job.__name__, job.version) for job in self._sessionjobs]
        for mouse_id, session_id in tracker.candidate_sessions(jobs):
            if (mouse_id, session_id) in visited_sessions:
                continue
            try:
                lease = reservations.acquire_session(session_id)
            except ColonyLockActive:
                raise
            except FileExistsError:
                continue
            visited_sessions.add((mouse_id, session_id))
            self._joblease = lease
            self._mouseid, self._sessionid = mouse_id, session_id
            source_session = None
            try:
                # Recheck after locking: another worker may have finished
                # these jobs since candidate discovery.
                pending = tracker.pending_jobs(jobs, session_id)
                if not pending:
                    continue
                if lease.lost:
                    raise RuntimeError("Automation job reservation was lost")
                try:
                    source_session = tracker.colony.sessions.load_session_from_id(
                        session_id, mouse_id)
                except (OSError, ValueError) as error:
                    self.log_warning(
                        f'Skipping session {mouse_id}/{session_id}: '
                        f'unable to load source files ({type(error).__name__}: {error})')
                    continue
                for job_class, identity in zip(self._sessionjobs, jobs):
                    if lease.lost:
                        raise RuntimeError("Automation job reservation was lost")
                    if identity in pending:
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

    def _load_colony(self):
        """Create an analysis handle without sharing the tracker's query state."""
        from lampyr.analysis.colony import Colony

        config = self.rig.config.readonly_copy()
        # Analysis initialization must not publish queued acquisition sessions.
        config.set('lampyr.enable_saveload_failsafe', False)
        return Colony(config=config)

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
    """Base class for jobs.

    Persist any required analysis outputs before run() returns successfully:
    automation then records completion while the reservation is still held.
    The automation recording session itself is saved later during shutdown.
    """
    slug : str = None
    version : str = None
    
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

@dataclass
class SessionJob(Job):
    """Analyze source_session while recording execution in the inherited session.

    Treat source_session as read-only: pending jobs for the same target share
    that object. Source IDs are saved as provenance; source_session is not.
    """
    source_session: Session = field(default=None, repr=False)
    source_mouse_id: str = None
    source_session_id: str = None

    def _configure(self):
        super()._configure()
        self._dump_exclusions += ['source_session']

@dataclass
class ArbitraryJob(Job):
    """Once-per-pass job with an independent reservation by slug/class name.

    There is no durable completion tracking or exclusion against colony/session
    jobs. Do not use this scope for work requiring those data-access guarantees.
    """
    pass
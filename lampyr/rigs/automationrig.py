"""Hardware-free automation rig and automation-only components."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from urllib.parse import quote

from lampyr.rigs.abstract import AbstractHardwareRig, Component
from lampyr.rigs.services import AutomationCoordinationService


class JobReservation(Component):
    """Reserve jobs, sessions, and resources through the coordination service."""

    def setup(self, coordination):
        self.coordination = coordination

    def acquire_colony(self, jobid):
        return self.coordination.lock("colony", jobid)

    def acquire_session(self, sessionid):
        return self.coordination.lock("session", sessionid)

    def raise_if_colony_locked(self):
        return self.coordination.raise_if_colony_locked()

    def wait_for_retry(self, delay):
        return self.coordination.wait_for_retry(delay)

    def acquire_arbitrary(self, resource_id):
        return self.coordination.lock("arbitrary", resource_id)

    def release_file(self, lease):
        return self.coordination.release_file(lease)


class ColonyJobTracker(Component):
    """Track successful colony runs by version and UTC completion time.

    A job runs once per UTC calendar day by default. Supplying interval_seconds
    instead makes it eligible after that many seconds since successful completion.
    """

    def setup(self, coordination):
        self.coordination = coordination
        self.runs_dir = coordination.automation_dir / ".runs" / "colony"

    def pending_jobs(self, jobs):
        """Return pending ``(jobid, version, interval_seconds)`` triples.

        Use None for interval_seconds to request daily UTC recurrence.
        Missing, malformed, older-version, or stale markers leave a job pending.
        """
        now = datetime.now(timezone.utc)
        return [(jobid, version, interval_seconds)
                for jobid, version, interval_seconds in jobs
                if not self._is_processed(jobid, version, interval_seconds, now)]

    def mark_completed(self, jobid, version):
        """Record success after results are saved, while holding the reservation.

        The caller must hold a valid colony-job lease. Yielding a job or a failed
        attempt must not call this method or advance its recurrence clock.
        """
        marker = self.runs_dir / f"{quote(str(jobid), safe='')}.json"
        with self.coordination.gate():
            marker.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "version": version,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }
            temporary = marker.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps(record), encoding="utf-8")
                temporary.replace(marker)
            finally:
                temporary.unlink(missing_ok=True)

    def _is_processed(self, jobid, version, interval_seconds, now):
        if interval_seconds is not None and (
                type(interval_seconds) not in (int, float)
                or not math.isfinite(interval_seconds) or interval_seconds <= 0):
            raise ValueError("interval_seconds must be None or a finite positive number")
        marker = self.runs_dir / f"{quote(str(jobid), safe='')}.json"
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not record["version"] >= version:
                return False
            timestamp = record["completed_at"]
            if not isinstance(timestamp, str):
                return False
            completed_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if completed_at.utcoffset() is None:
                return False
            completed_at = completed_at.astimezone(timezone.utc)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return False
        if completed_at > now:
            return False
        if interval_seconds is None:
            return completed_at.date() == now.date()
        return (now - completed_at).total_seconds() < interval_seconds


class SessionJobTracker(Component):
    """Find candidate sessions and record completed automation job runs."""

    def setup(self, config, coordination):
        from lampyr.analysis.colony import Colony
        from lampyr.config import Config

        if isinstance(config, Config):
            config = config.readonly_copy()
        else:
            config = Config(sync=False)
        config.set("lampyr.enable_saveload_failsafe", False)
        self.colony = Colony(config=config, keep="none", skip_bad_sessions=False)
        self.coordination = coordination
        self.runs_dir = coordination.automation_dir / ".runs"

    def candidate_sessions(self, jobs):
        """Return ``(mouse_id, session_id)`` pairs still needing a job run.

        ``jobs`` is a sequence of ``(jobid, version)`` tuples. A session is
        excluded only when it has a valid run marker for every job. A marker
        is invalid when its recorded version is older than the requested one
        (i.e. the job's version has since been incremented).
        """
        return [(mid, sid) for mid, sid, _ in self.candidate_session_metadata(jobs)]

    def candidate_session_metadata(self, jobs):
        """Return ``(mouse_id, session_id, metadata)`` for unfinished sessions.

        Metadata comes from mouse history, not full session files. The existing
        candidate_sessions() API remains available when only IDs are needed.
        """
        all_sessions = []
        for entry in self.colony.sessions().entries():
            metadata = deepcopy(entry)
            mouse_id = metadata['mouseid']
            session_id = self.colony._sessionid(metadata)
            if session_id is None:
                continue
            metadata['sessionid'] = session_id
            all_sessions.append((mouse_id, session_id, metadata))
        all_sessions.sort(key=lambda candidate: candidate[:2])
        return [(mid, sid, metadata) for mid, sid, metadata in all_sessions
                if not self._is_run_through(sid, jobs)]

    def pending_jobs(self, jobs, session_id):
        """Return job/version pairs still needing work on one session."""
        return [(jobid, version) for jobid, version in jobs
                if not self._is_processed(jobid, version, session_id)]

    def mark_completed(self, jobid, version, session_id):
        """Write a session/job completion marker under the coordination guard."""
        marker = self.runs_dir / session_id / f"{quote(str(jobid), safe='')}.json"
        with self.coordination.gate():
            marker.parent.mkdir(parents=True, exist_ok=True)
            temporary = marker.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps({"version": version}), encoding="utf-8")
                temporary.replace(marker)
            finally:
                temporary.unlink(missing_ok=True)

    def _is_run_through(self, session_id, jobs):
        return all(self._is_processed(jobid, version, session_id)
                   for jobid, version in jobs)

    def _is_processed(self, jobid, version, session_id):
        marker = self.runs_dir / session_id / f"{quote(str(jobid), safe='')}.json"
        if not marker.is_file():
            return False
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(record, dict) and record.get("version", -1) >= version


class AutomationRig(AbstractHardwareRig):
    """Provide the rig lifecycle expected by ``Segment`` without hardware."""

    def setup(self, automation_dir=None):
        if automation_dir is None:
            shared_dir = self.config.get("lampyr.mice_directory")
            if shared_dir is None:
                raise ValueError("Provide automation_dir or configure lampyr.mice_directory")
            automation_dir = Path(shared_dir) / "AUTOMATION"
        coordination = AutomationCoordinationService(automation_dir)
        self.register_service("coordination", coordination)
        self.register_component("jobreservation", JobReservation(coordination))
        self.register_component("colonyjobtracker", ColonyJobTracker(coordination))
        self.register_component("sessionjobtracker", SessionJobTracker(self.config, coordination))

    def start(self):
        """Enable automation coordination without initializing hardware."""
        self.coordination.start()

    def stop(self):
        """Stop lease renewal and release automation reservations."""
        self.coordination.stop()

    def disconnect(self):
        """Shut down automation coordination safely without controlling hardware."""
        self.coordination.disconnect()

    def dump(self):
        """Return empty rig data in the format expected by ``Segment.dump``."""
        properties = {
            "RIG_TYPE": self.__class__.__name__,
            "RIG_NAME": "AUTOMATION",
        }
        return properties, {}, []

    def calibrate(self, _input_func, _output_func):
        return True

    def configure(self, _input_func, _output_func):
        return True

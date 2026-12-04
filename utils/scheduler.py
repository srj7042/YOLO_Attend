"""
Background daemon scheduler for automatic semester progression.

Runs periodically inside the Flask process (outside TESTING and Flask's
outer reloader parent) without requiring external dependencies like APScheduler.
"""
import logging
import os
import threading

logger = logging.getLogger(__name__)

_scheduler_started = False
_scheduler_lock = threading.Lock()


def start_semester_scheduler(app, interval_seconds=300):
    """
    Start a daemon background thread that periodically calls
    `run_due_semester_transitions(app)`.
    Safe against duplicate starts and Flask debug reloader double-spawning.
    """
    global _scheduler_started

    if app.config.get('TESTING') or os.environ.get('DISABLE_SEMESTER_SCHEDULER') == '1':
        return False

    # When Flask debug reloader is active, only run in the child worker process
    if app.debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return False

    with _scheduler_lock:
        if _scheduler_started:
            return False
        _scheduler_started = True

    stop_event = threading.Event()
    app.extensions['semester_scheduler_stop'] = stop_event

    def _loop():
        from utils.semester_progression_service import run_due_semester_transitions

        # Brief initial delay so app startup finishes cleanly
        if stop_event.wait(5):
            return
        while not stop_event.is_set():
            try:
                run_due_semester_transitions(app)
            except Exception:
                logger.exception("Unhandled error in semester progression scheduler loop")
            if stop_event.wait(interval_seconds):
                break

    thread = threading.Thread(target=_loop, name='SemesterProgressionScheduler', daemon=True)
    thread.start()
    app.extensions['semester_scheduler_thread'] = thread
    logger.info("Started SemesterProgressionScheduler (interval=%ss)", interval_seconds)
    return True

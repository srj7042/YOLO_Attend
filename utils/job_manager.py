import os
import json
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor

class AttendanceJobManager:
    """
    Thread-safe persistent job manager for asynchronous attendance processing.
    Tracks live percentage progress and human-readable status messages.
    Persists job state to disk to survive server/process reboots.
    """
    def __init__(self, max_workers=2, storage_dir='uploads/jobs'):
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.jobs = {}
        self.lock = threading.Lock()
        self.storage_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), storage_dir)
        os.makedirs(self.storage_dir, exist_ok=True)

    def _persist(self, job_data):
        try:
            job_id = job_data.get('job_id')
            if job_id:
                path = os.path.join(self.storage_dir, f"{job_id}.json")
                with open(path, 'w') as f:
                    json.dump(job_data, f, indent=2)
        except Exception as e:
            print(f"[JOB-PERSIST-ERR] {e}")

    def create_job(self):
        job_id = uuid.uuid4().hex[:12]
        with self.lock:
            data = {
                'job_id': job_id,
                'status': 'queued',
                'progress': 5,
                'message': 'Job created. Preparing images...',
                'result': None,
                'error': None
            }
            self.jobs[job_id] = data
            self._persist(data)
        return job_id

    def update_job(self, job_id, progress, message, status='running'):
        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id]['progress'] = progress
                self.jobs[job_id]['message'] = message
                self.jobs[job_id]['status'] = status
                self._persist(self.jobs[job_id])

    def complete_job(self, job_id, result):
        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id]['progress'] = 100
                self.jobs[job_id]['status'] = 'completed'
                self.jobs[job_id]['message'] = 'Classroom attendance processed successfully!'
                self.jobs[job_id]['result'] = result
                self._persist(self.jobs[job_id])

    def fail_job(self, job_id, error_msg):
        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id]['status'] = 'failed'
                self.jobs[job_id]['error'] = error_msg
                self.jobs[job_id]['message'] = f"Processing error: {error_msg}"
                self._persist(self.jobs[job_id])

    def get_job(self, job_id):
        with self.lock:
            if job_id in self.jobs:
                return self.jobs[job_id]
            # Fallback to persistent disk storage
            path = os.path.join(self.storage_dir, f"{job_id}.json")
            if os.path.exists(path):
                try:
                    with open(path, 'r') as f:
                        data = json.load(f)
                        self.jobs[job_id] = data
                        return data
                except Exception:
                    pass
            return None

    def submit_task(self, fn, *args, **kwargs):
        """Submit a background job function to the thread pool."""
        return self.executor.submit(fn, *args, **kwargs)

# Global singleton instance
attendance_jobs = AttendanceJobManager()

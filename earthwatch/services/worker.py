import logging
import threading

from ..common import now


logger = logging.getLogger("earthwatch.worker")


class IngestionWorker:
    def __init__(self, queue, settings):
        self.queue = queue
        self.settings = settings
        self.stop_signal = threading.Event()
        self.thread = None
        self.last_success = None
        self.last_error = None

    def _run(self):
        while not self.stop_signal.is_set():
            try:
                self.queue.process()
                self.last_success = now()
                self.last_error = None
            except Exception as error:
                self.last_error = type(error).__name__
                logger.exception("Ingestion worker cycle failed")
            self.stop_signal.wait(self.settings.poll_seconds)

    def start(self):
        if not self.settings.watch or (self.thread and self.thread.is_alive()):
            return
        self.stop_signal.clear()
        self.thread = threading.Thread(target=self._run, name="earthwatch-worker", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_signal.set()
        if self.thread:
            self.thread.join()

    def status(self):
        return {"enabled": self.settings.watch, "running": bool(self.thread and self.thread.is_alive()),
                "last_success": self.last_success, "last_error": self.last_error,
                "poll_seconds": self.settings.poll_seconds}
import os
from celery import Celery
from celery.signals import task_failure, task_postrun, task_prerun

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

app = Celery('taptap')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()


# Task telemetry for Platform › Server (core/task_telemetry.py): run time and memory growth per task.
@task_prerun.connect
def _telemetry_start(task_id=None, task=None, **_):
    try:
        from core.task_telemetry import started
        started(task_id, task)
    except Exception:
        pass


@task_postrun.connect
def _telemetry_end(task_id=None, task=None, state=None, **_):
    try:
        from core.task_telemetry import finished
        finished(task_id, task, state or 'SUCCESS')
    except Exception:
        pass


@task_failure.connect
def _telemetry_failed(task_id=None, sender=None, **_):
    try:
        from core.task_telemetry import finished
        finished(task_id, sender, 'FAILURE')
    except Exception:
        pass

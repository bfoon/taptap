from celery import shared_task
from django.utils import timezone

from .models import Router, RouterSyncJob
from .sync import sync_router


ACTIVE_SYNC_STATES = ("queued", "running")


def enqueue_router_sync(router, requested_by=None):
    """Queue one router if it does not already have a pending/running job. A standby for an EasyHotSpot box is not
    synced while the box answers (core/twin_watch.py): TapTap only hears it and copies the box's vouchers to it."""
    from .twin_watch import led
    t = led(router)
    if t is not None and not t.failover_since:
        raise ValueError(f'{router.name} is standing by for {t.primary.name}: TapTap does not sync it while '
                         f'{t.primary.name} answers. It syncs again the moment it takes over.')
    existing = router.sync_jobs.filter(status__in=ACTIVE_SYNC_STATES).order_by("-created_at").first()
    if existing:
        return existing, False

    job = RouterSyncJob.objects.create(
        business=router.business,
        router=router,
        requested_by=requested_by,
        status="queued",
        progress=0,
        phase="Queued — waiting for background worker",
    )
    try:
        result = sync_router_task.delay(job.pk)
    except Exception as exc:
        job.status = "failed"
        job.phase = "Could not queue background job"
        job.error = str(exc)
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "phase", "error", "finished_at", "updated_at"])
        raise
    job.celery_task_id = result.id
    job.save(update_fields=["celery_task_id", "updated_at"])
    return job, True


def _complete_job(job, summary):
    warning_count = len(summary.get("errors") or [])
    job.status = "success"
    job.progress = 100
    job.phase = "Completed" + (f" with {warning_count} warning(s)" if warning_count else "")
    job.summary = summary
    job.error = ""
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "progress", "phase", "summary", "error", "finished_at", "updated_at"])
    try:    # a sync started gently (busy router, overdue) is over: the next one decides afresh (core/sync_control.py)
        from .sync_control import job_done
        job_done(job.router)
    except Exception:
        pass
    try:    # member profiles that sign idle members out are corrected right after a sync
        from .member_keepalive import ensure_member_profiles
        ensure_member_profiles(job.router)
    except Exception:
        pass
    try:    # then every voucher is checked against the router and what differs is healed (core/sync_doctor.py)
        from .sync_doctor import schedule
        schedule(job)
    except Exception:
        pass
    return summary


@shared_task(ignore_result=True)
def sync_doctor_task(job_id):
    """After a full sync: compare every voucher with the router and heal what differs (core/sync_doctor.py)."""
    from .sync_doctor import run
    return bool(run(job_id))


@shared_task(bind=True, acks_late=True)
def sync_router_task(self, job_id):
    """
    Agent routers use TapTap Tunnel first and automatically fall back to the
    existing TapTap Link inventory path if the tunnel is unhealthy.
    """
    job = RouterSyncJob.objects.select_related("router", "business").get(pk=job_id)
    router = job.router
    job.status = "running"
    job.progress = max(job.progress, 1)
    job.phase = "Background worker started"
    job.started_at = timezone.now()
    job.error = ""
    job.save(update_fields=["status", "progress", "phase", "started_at", "error", "updated_at"])

    def progress(percent, phase):
        RouterSyncJob.objects.filter(pk=job.pk).update(
            progress=percent,
            phase=phase,
            updated_at=timezone.now(),
        )

    try:
        if router.connection_mode == "agent":
            from .tunnel import mark_tunnel_error, tunnel_ready

            if tunnel_ready(router):
                progress(3, "TapTap Tunnel online — opening RouterOS API")
                try:
                    summary = sync_router(router, progress=progress)
                    return _complete_job(job, summary)
                except Exception as tunnel_exc:
                    mark_tunnel_error(router, tunnel_exc)
                    progress(5, "Tunnel unavailable — falling back to TapTap Link")

            from .agent_inventory import start_agent_inventory_sync
            return start_agent_inventory_sync(job)

        summary = sync_router(router, progress=progress)
        return _complete_job(job, summary)

    except Exception as exc:
        now = timezone.now()
        if getattr(router, "connection_mode", "api") != "agent":
            from .live import note_failure      # a failed sync is one failure, not an outage (core/uptime_guard)
            note_failure(router, exc, now)
        job.status = "failed"
        job.phase = "Synchronization failed"
        job.error = str(exc)
        job.finished_at = now
        job.save(update_fields=["status", "phase", "error", "finished_at", "updated_at"])
        try:
            from .notify import notify
            notify(
                router.business,
                "sync_failed",
                f"Sync failed for {router.name}",
                f"{router.name}: {str(exc)[:300]}",
                link="/routers/",
                key=f"sync:{router.pk}",
            )
        except Exception:
            pass
        raise


@shared_task(ignore_result=True)
def live_watch_all():
    from .live import watch_all
    watch_all()


@shared_task(ignore_result=True)
def live_housekeeping_task():
    """Every 30 s: the live pass's other jobs (blacklist, sharing, app control, alerts, monitors…), so router
    checks never wait for them (core/live.housekeeping)."""
    from .live import housekeeping
    housekeeping()


@shared_task(ignore_result=True)
def router_pulse_task():
    """Every few seconds: a quick connection check of every Direct API / Tunnel router (core/router_pulse)."""
    from .router_pulse import pulse
    pulse()


@shared_task(ignore_result=True)
def watch_router_task(router_id):
    """A full live check of one router now (the pulse saw an offline router answer again)."""
    from .live import _watch_in_thread
    return _watch_in_thread(router_id, True)


@shared_task(ignore_result=True)
def deliver_notifications():
    """Deliver business notifications and opt-in member expiry reminders."""
    from .notify import deliver
    from .member_notifications import send_due_member_reminders

    deliver()
    send_due_member_reminders()
    try:                                   # scheduled member pause / unpause (core/member_support.py)
        from .member_support import run_due
        run_due()
    except Exception:
        import logging
        logging.getLogger('taptap.members').exception('member schedules failed')


@shared_task(ignore_result=True, queue="live")
def process_inventory_piece(cmd_id):
    from .agent_inventory import process_piece
    process_piece(cmd_id)


@shared_task(ignore_result=True)
def record_inventory_job(router_id, job_id, errors=None):
    """Note missing Link inventory tables on their sync job (kept out of the router's check-in)."""
    from .agent_inventory import record_job
    record_job(router_id, job_id, errors)


@shared_task(ignore_result=True)
def settle_link_router(router_id):
    """Finish stalled or overlong Link syncs for one router (kept out of the router's check-in)."""
    from .agent_inventory import settle_router
    router = Router.objects.select_related('business').filter(pk=router_id).first()
    if router:
        settle_router(router)


@shared_task(ignore_result=True)
def prune_agent_commands():
    """Hourly: delete old finished TapTap Link commands so Link bookkeeping stays fast."""
    from .agent_inventory import prune_commands
    prune_commands()


@shared_task(ignore_result=True)
def redeploy_portal(business_id):
    """Re-install the voucher portal on routers that have it (after page, plan or branding changes)."""
    from .models import Business
    from .portal_deploy import deploy
    business = Business.objects.filter(pk=business_id).first()
    if not business:
        return
    for dep in business.portal_deployments.select_related('router').filter(status__in=['installed', 'queued', 'failed']):
        deploy(dep.router)


@shared_task(ignore_result=True)
def push_ehs_designs(business_id):
    """Voucher Studio designs changed: send them to the business's EasyHotSpot boxes (core/ehs_designs.py)."""
    from .ehs_designs import push_business
    push_business(business_id)


@shared_task(ignore_result=True)
def chat_email_missed():
    """Email chat messages people have not read (Chat settings → email me unread messages)."""
    from .chat import email_missed
    return email_missed()


@shared_task(ignore_result=True)
def chat_purge_images():
    """Delete chat photos older than CHAT_IMAGE_DAYS (7) for good — hourly."""
    from .chat_media import purge_expired
    return purge_expired()


@shared_task(ignore_result=True)
def chat_purge_voice():
    """Delete voice messages 1 minute after they were first played (and unheard ones after 7 days) — every 15 s."""
    from .chat_media import purge_voice
    return purge_voice()


# Vouchers first: their own queue and worker ("vouchers" in docker-compose.yml), so a voucher change never
# waits behind a full sync (default worker) or the all-router live loop ("live" worker). The live worker also
# listens to "vouchers", so nothing is stranded where the dedicated worker is not deployed yet.
VOUCHER_QUEUE = "vouchers"


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def push_vouchers_task(router_id, voucher_ids, sweep=False):
    """Send only these vouchers to one router (no full sync).

    Members go through the member-exact sender. ``sweep``: a retry by the voucher sweeper — its result sets
    the router's backoff (core/voucher_ready.after_sweep_push). A first push that fails is released at once,
    so the sweeper retries it within seconds instead of the next full sync."""
    from .models import Router, Voucher
    from .voucher_push import push_now
    router = Router.objects.filter(pk=router_id).select_related('business').first()
    if not router:
        return 0, 0
    member_ids = set(Voucher.objects.filter(pk__in=list(voucher_ids), login_type='member').values_list('pk', flat=True))
    plain = [i for i in voucher_ids if i not in member_ids]
    sent = failed = 0
    try:
        if plain:
            s, f = push_now(router, plain)
            sent, failed = sent + s, failed + f
        if member_ids:
            from .member_sync import push_members
            s, f = push_members(member_ids)
            sent, failed = sent + s, failed + f
    finally:
        if sweep:
            from .voucher_ready import after_sweep_push
            after_sweep_push(router_id, voucher_ids, sent, failed)
    return sent, failed


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def sweep_vouchers_task():
    """Every few seconds: vouchers / members whose push failed are sent again (core/voucher_ready.sweep)."""
    from .voucher_ready import sweep
    try:   # vouchers someone asked to go first on Direct API / Tunnel routers: retried until confirmed
        from .voucher_priority import tick_api
        tick_api()
    except Exception:
        import logging
        logging.getLogger('taptap.vprio').exception('priority tick')
    return sweep()


@shared_task(ignore_result=True)
def refresh_portals_task():
    """Hourly: routers with an outdated copy of the login page get the current one (core/voucher_ready)."""
    from .voucher_ready import refresh_portals
    return refresh_portals()


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def instant_router_task(voucher_id):
    """The router steps a staff save queued for one voucher (core/instant.py), oldest first."""
    from .instant import run_queue
    return run_queue(voucher_id)


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def push_members_task(voucher_ids):
    """Send these members to their routers with the member-exact sender (write, read back, retry)."""
    from .member_sync import push_members
    return push_members(voucher_ids)


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def forget_mac_task(voucher_id, mac):
    """Remove a locked phone's old MAC (session + cookie) from the router after it changed MAC."""
    from .device_lock import forget_mac_now
    from .models import Voucher
    v = Voucher.objects.filter(pk=voucher_id).select_related('router').first()
    if v and v.router_id:
        forget_mac_now(v, mac)


@shared_task(ignore_result=True)
def router_schedules_task():
    """Every minute: scheduled router restarts / shutdowns — heads-up, quiet moment, run, back online (core/router_schedules.py)."""
    from .router_schedules import tick
    return tick()


@shared_task(ignore_result=True)
def fit_missions_task():
    """Every minute: Fit missions — heads-ups, due jobs, quiet moments, conditions, and "the router is back" (core/fit_missions.py)."""
    from .fit_missions import tick
    return tick()


@shared_task(ignore_result=True)
def market_tick():
    """TapTap Market: expire unpaid reservations/orders, close batches at their sell-by date, hand finished batches over
    to their buyer, send and follow Wave payouts (core/market_owner.py)."""
    from .market_owner import tick
    return tick()


@shared_task(ignore_result=True)
def investor_tick():
    """Investors: book finished days of earnings, then send the daily summaries that are due (core/investors.py)."""
    from .investors import tick
    return tick()


@shared_task(ignore_result=True)
def router_migration_task(migration_id):
    """Router › Migrate: bring profiles, vouchers, members, router users and bindings to another router (core/router_migrate)."""
    from .router_migrate import run
    run(migration_id)


@shared_task(ignore_result=True)
def router_twin_mirror_task(twin_id, user_id=None):
    """Router twins › Mirror now: bring the standby up to date at once (core/router_twin)."""
    from django.contrib.auth.models import User
    from .models_router_twin import RouterTwin
    from .router_twin import mirror_now
    twin = RouterTwin.objects.select_related('primary', 'standby', 'business').filter(pk=twin_id).first()
    if twin is not None:
        mirror_now(twin, user=User.objects.filter(pk=user_id).first() if user_id else None)


@shared_task(ignore_result=True)
def disk_care_tick():
    """Every 10 minutes: TapTap's own safe disk clean-ups when the disk runs low (core/disk_care.py)."""
    from .disk_care import auto_tick, trend
    trend()                                         # keeps the "fills in N days" alert current
    return auto_tick()


@shared_task(ignore_result=True)
def server_monitor_alerts():
    """Every minute: email platform staff about server alerts from the host monitor (core/server_monitor.py)."""
    from .server_monitor import check_alerts
    return check_alerts()


@shared_task(ignore_result=True, queue=VOUCHER_QUEUE)
def plan_rollout_task(change_id, only_failed=False):
    """A plan's new devices / speed sent to the router profile on each of its routers (core/plan_edit.py)."""
    from .plan_edit import run_rollout
    return run_rollout(change_id, only_failed)


@shared_task(ignore_result=True)
def line_speed_task(test_ids):
    """Speed tests of a Direct API / Tunnel router's internet lines, one after the other (core/line_speed.py)."""
    from .line_speed import run_batch
    return run_batch(test_ids)


@shared_task(ignore_result=True)
def line_auto_router_task(router_id, why='test'):
    """Automatic main line: make the fastest working line main when it is clearly faster (core/line_speed.py)."""
    from .line_speed import auto_router
    auto_router(router_id, why)


@shared_task(ignore_result=True)
def line_auto_task():
    """Every 10 minutes: Automatic routers get their due speed tests and a fresh look (core/line_speed.py)."""
    from .line_speed import periodic
    periodic()


@shared_task(ignore_result=True)
def online_pool_refill(router_id):
    """Online sales: top up one hotspot's ready vouchers after a sale (core/online_pool.py)."""
    from .online_pool import refill_router
    refill_router(router_id)


@shared_task(ignore_result=True)
def online_pool_tick():
    """Online sales: every 3 minutes, keep each open shop's ready vouchers topped up; hotspot leases start and end
    on time (core/online_pool.py, core/market_lease.py)."""
    from .online_pool import tick
    tick()
    try:
        from .market_lease import tick as lease_tick
        lease_tick()
    except Exception:
        import logging
        logging.getLogger('taptap.lease').exception('lease tick')


@shared_task(ignore_result=True)
def community_tick():
    """TapTap Community: the Monday-morning "this week in the community" push to people who have not been by."""
    from .community import tick
    tick()


@shared_task(ignore_result=True)
def fleet_geolocate(box_id):
    """EasyHotSpot fleet: place one box on the map from its internet address (core/ehs_fleet.py)."""
    from .ehs_fleet import geolocate
    from .models_fleet import EhsBox
    box = EhsBox.objects.filter(pk=box_id).first()
    if box is not None and not box.private:
        geolocate(box)


@shared_task(ignore_result=True)
def cdn_housekeeping():
    """TapTap CDN, every 2 minutes: fingerprints from the origins, public updates checked against the vendor,
    approved releases on the CDN, the month closed on the 1st (core/cdn.py)."""
    from .cdn import housekeeping
    return housekeeping()


@shared_task(ignore_result=True)
def fleet_housekeeping():
    """EasyHotSpot fleet, every 5 minutes: places, update verdicts against the newest version, boxes gone quiet."""
    from .ehs_fleet import housekeeping
    return housekeeping()


@shared_task
def twin_failover_notice(twin_pk):
    """A standby took over from its EasyHotSpot box (core/twin_watch.py): open the failover event, tell the owner."""
    from .models_router_twin import RouterTwin
    from .router_twin import on_down
    t = RouterTwin.objects.select_related('primary').filter(pk=twin_pk).first()
    if t is not None and t.failover_since:
        on_down(t.primary)
    return bool(t)

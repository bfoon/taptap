import importlib
import logging

from django.apps import AppConfig

logger = logging.getLogger("taptap.core")

def _install_optional(module_name, install_name="install"):
    try:
        module = importlib.import_module(f"core.{module_name}")
    except ModuleNotFoundError as exc:
        if exc.name in {f"core.{module_name}", module_name}:
            logger.info("Optional TapTap module not installed: %s", module_name)
            return False
        raise
    installer = getattr(module, install_name, None)
    if not callable(installer):
        logger.warning("TapTap module core.%s has no callable %s()", module_name, install_name)
        return False
    installer()
    return True

class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def import_models(self):
        super().import_models()
        importlib.import_module("core.models_cash")
        importlib.import_module("core.models_free_access")
        importlib.import_module("core.models_member_plans")
        importlib.import_module("core.models_portal_call")
        importlib.import_module("core.models_mobile")
        importlib.import_module("core.models_member_arrears")
        importlib.import_module("core.models_member_portal")
        importlib.import_module("core.models_sticky_exclusions")
        importlib.import_module("core.models_voucher_sticky")
        importlib.import_module("core.models_fup_manual")
        importlib.import_module("core.models_permanent_device")
        importlib.import_module("core.models_collaboration_buy")
        importlib.import_module("core.models_roaming")
        importlib.import_module("core.models_control_designer")
        importlib.import_module("core.models_backup_storage")
        importlib.import_module("core.models_investors")
        importlib.import_module("core.models_agent_benefits")
        importlib.import_module("core.models_config_studio")

    def ready(self):
        from . import team  # noqa: F401
        _install_optional("expired_portal")
        _install_optional("support_access")
        _install_optional("support_presence")
        _install_optional("hotspot_recovery")
        _install_optional("mac_roaming")
        _install_optional("shared_voucher_stability")
        _install_optional("shared_voucher_device_control")
        _install_optional("link_system_health")
        _install_optional("voucher_entry_security")
        _install_optional("link_sync_reliability")
        _install_optional("link_safe_command_compat")
        _install_optional("member_router_alignment")
        _install_optional("member_time_stability")
        _install_optional("member_arrears")
        _install_optional("member_self_service")
        _install_optional("sticky_exclusions")
        _install_optional("voucher_sticky_exemption")
        _install_optional("voucher_qr")
        _install_optional("permanent_device")
        _install_optional("fup_manual")
        _install_optional("business_collaboration")
        _install_optional("business_roaming")
        _install_optional("online_buy")
        _install_optional("wave_pay")           # Platform › Wave: one Wave account for all; each business's Wave number(s) + split payouts
        _install_optional("protection_state_fix")
        _install_optional("traffic_speed")
        _install_optional("free_access")
        _install_optional("control_designer")
        _install_optional("backup_server")
        _install_optional("config_studio")     # Config Studio: tiles → virtual router → backup → deploy with an undo timer
        _install_optional("account_navigation")
        _install_optional("investors")
        _install_optional("router_assign")
        _install_optional("wan_doctor")      # Internet Doctor: hooks Internet Lines apply/undo/script and adds a Fit tool
        _install_optional("wan_link")          # Internet lines through TapTap Link, with an on-router undo timer
        _install_optional("line_hub")          # Line Hub: every gateway, who is on which line, moves, NAT / firewall / DHCP / TapTap's line
        _install_optional("line_speed")        # each line's speed, TapTap ↔ router, and which line is main (manual / automatic)
        _install_optional("line_fit")          # packet size and port power of every line, fixed from TapTap; restart alerts
        _install_optional("voucher_fastlane")   # voucher changes reach the router at once; newest Link command wins; real reset
        _install_optional("member_sync")        # members too: catches QuerySet.update() changes; exact member sender
        _install_optional("voucher_ready")      # login guarantee: voucher on the router before the login; refused logins heal; retries
        _install_optional("probe_guard")        # phones' connection tests always need a login: the login page always opens
        _install_optional("landing")            # adverts on the public landing page, managed on the platform console
        _install_optional("partners")           # agents and resellers: their own sign-up, portal, top-ups from Wi-Fi owners
        _install_optional("app_download")       # the TapTap phone app: download it from the landing page and /app/
        _install_optional("tiklab")             # TikLab, the free MikroTik simulator: downloads + manual from the landing page
        _install_optional("views_sync_control")  # Sync control page: when and how TapTap syncs each router
        _install_optional("dhcp_guard")         # the lines' own DHCP renewals are never marked, NATed or blocked
        _install_optional("market")             # TapTap Market: batches for sale with due diligence, resold with mobile money
        _install_optional("market_vetting")     # TapTap vets sellers before they may list on the Market
        _install_optional("views_community")    # TapTap Community: owners, agents, resellers and TapTap talk, ask and help
        _install_optional("market_lease")       # Market › Hotspots for lease: a lessee earns a hotspot's online sales for a while
        _install_optional("free_drop")          # Bonanza › Free Wi-Fi: free hours, happy hours, lucky draws, gift time (no wheel)
        _install_optional("happy_hour")         # happy hour on the login page: one tap, free Wi-Fi (core/happy_hour.py)
        _install_optional("router_twin")        # Router twins (a standby that has everything, failover) and router-to-router migration
        _install_optional("team_performance")   # Team › Performance: what each person made, sold and holds in cash; Fit tool
        _install_optional("team_tally")         # Team › Performance as PDF tally sheets (core/pdf_lite.py)
        _install_optional("fit_members")        # Fit can look after members and member plans (Take action)
        _install_optional("fit_monitors")   # last: wraps device_lock.claim() outside every other rule
        _install_optional("login_addresses")  # easy addresses customers type (taptap.wifi) → online sign-in
        _install_optional("mobile_push")    # every new bell alert (business alerts, tracking) also reaches the phones
        _install_optional("member_shield")  # after every Link-queue wrapper: members with time left are never signed out automatically
        _install_optional("features")       # very last: hides menu links of switched-off modules after every add-on has added its own
        _install_optional("url_alignment")  # after everything: URLs use each add-on's view (the URLconf loads early at startup)

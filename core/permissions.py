"""Team roles and permissions for TapTap business accounts.

Every business has one owner (Business.user) and any number of team members
(TeamMember). Access is permission-based: a role is just a named bundle of
permissions, and every URL in the app is mapped to the permission it needs.
The TeamAccessMiddleware enforces this map on every request, so hiding a menu
item is only cosmetic — the server refuses the page or action either way.

URLs that are not listed below are refused for team members (fail closed), so a
new page must be added to URL_PERMS before staff can use it. Owners and platform
staff viewing as an owner are never restricted.
"""

# ── permissions ─────────────────────────────────────────────────────────────
PERMISSIONS = {
    'dashboard.view': 'Overview dashboard (vouchers, routers, monthly sales)',
    'sales.daily': 'Daily sales summary',
    'vouchers.view': 'See vouchers, batches and voucher details',
    'vouchers.create': 'Generate vouchers, single vouchers, assign batches, print',
    'vouchers.support': 'Voucher support: enable/disable, reset MAC, active users, missing-voucher reports',
    'vouchers.warn': 'Warn a customer / device: pause the internet until they read a message and press "I agree" — Owner and Admin only',
    'vouchers.rollback': 'Roll a voucher back to its full time while less than half of it is used — Owner and Admin only',
    'vouchers.manage': 'Change voucher codes, delete unused vouchers and batches (to the bin) and expired vouchers',
    'plans.manage': 'Create and edit plans and prices; delete plans whose vouchers were never used (to the bin)',
    'plans.delete_used': 'Delete plans whose vouchers have been used (to the bin) — Owner and Admin only',
    'reports.view': 'Voucher & sales reports',
    'finance.view': 'Full finance: overview, sales, expenses, profit & loss',
    'finance.manage': 'Record/void sales, expenses, agents and finance settings',
    'finance.agents': 'Agent balances (agent report)',
    'agents.view': 'Agent statements',
    'finance.collect': 'Collect cash from agents',
    'network.manage': 'Routers, IP bindings, topology, traffic, security and alerts',
    'studio.manage': 'Portal studio, voucher designer and adverts',
    'settings.manage': 'Business settings and email alerts',
    'team.manage': 'Create and manage team accounts',
    'payroll.manage': 'Staff pay: set salaries and commission deals, pay staff, payslips (sensitive)',
    'subscription.manage': 'Pay for / renew the TapTap subscription',
}
ALL_PERMISSIONS = frozenset(PERMISSIONS)
# Permissions that only come with a role, never as an extra on top of one.
NEVER_EXTRA = frozenset({'plans.delete_used', 'vouchers.warn', 'vouchers.rollback'})

# ── roles ───────────────────────────────────────────────────────────────────
# (label, description, permissions, landing url name)
ROLES = {
    'owner': ('Owner', 'Full rights to everything, including billing and the team.', ALL_PERMISSIONS, 'dashboard'),
    'admin': ('Admin', 'Runs the business day to day and manages non-admin staff. Cannot pay for the subscription.',
              ALL_PERMISSIONS - {'subscription.manage'}, 'dashboard'),
    'finance': ('Finance', 'Voucher reports, agent reports and collecting cash from agents.',
                frozenset({'sales.daily', 'reports.view', 'finance.agents', 'agents.view', 'finance.collect'}), 'reports'),
    'voucher_creator': ('Voucher creator', 'Generates, assigns and prints vouchers.',
                        frozenset({'vouchers.view', 'vouchers.create'}), 'generate_vouchers'),
    'voucher_support': ('Voucher support', 'Helps customers: looks up vouchers, enables/disables them, resets MACs, sees active users.',
                        frozenset({'vouchers.view', 'vouchers.support'}), 'vouchers'),
    'viewer': ('View only', 'Can only see daily sales.', frozenset({'sales.daily'}), 'sales_daily'),
}
STAFF_ROLES = [(k, v[0]) for k, v in ROLES.items() if k != 'owner']

# ── url name → permission (a tuple means "any of these") ────────────────────
_NETWORK = '''routers router_agent_register router_inventory routers_sync_all router_sync_status router_sync router_test
router_delete router_wan_name router_control router_cleanup_scan router_cleanup_clean router_cleanup_job router_cleanup_copy router_cleanup_download router_restore_upload router_restore_prepare router_restore_start router_restore_status router_restore_helper router_config_refresh router_resource_api router_config_apply router_interface_role
router_quick_recipe router_telemetry ip_bindings ip_bindings_data ip_binding_set ip_binding_action topology topology_graph
topology_live topology_refresh security security_sticky sharing_save sharing_case sharing_trust_remove security_ack security_rescan security_fix security_plan_limits security_sharing security_admin_account security_protection wan_designer wan_detect wan_preview
wan_apply wan_confirm wan_undo wan_status wan_script router_port port_action router_reboot router_backups
router_backup_download live_now incident_fix incident_ignore incident_fix_all traffic traffic_now traffic_data
traffic_cdn app_control app_rule_save app_rule_global app_rule_action node_devices device_detail device_alert_toggle alerts alert_rule_save alert_rule_action alerts_read event_rule_save event_rule_preset event_rule_action router_link router_link_action
router_link_status devices device_action topology_routers topology_router_find topology_router_action topology_router_probe
topology_field topology_field_save topology_geo topology_labels port_blink network_tools network_tools_run network_tools_test network_tools_path network_tools_devices network_tools_verdict network_tools_save_chain network_tools_blob network_tools_sink
router_move router_move_preview router_schedules router_schedule_save router_schedule_action
flow_lines flow_idle flow_slow flow_slow_scan flow_dhcp'''.split()
_STUDIO = '''portal_studio portal_editor portal_qr portal_online_prepare portal_action portal_export portal_deploy portal_deploy_status voucher_designs
voucher_design_editor voucher_design_action ads ad_save ad_action portal_call_settings portal_call_live'''.split()

URL_PERMS = {
    'dashboard': 'dashboard.view',
    'bonanza_list': 'vouchers.view', 'bonanza_spins': 'vouchers.view', 'bonanza_new': 'vouchers.manage', 'bonanza_edit': 'vouchers.manage',
    'bonanza_status': 'vouchers.manage', 'bonanza_payout': 'vouchers.support',
    'sales_daily': ('sales.daily', 'finance.view'),
    'vouchers': 'vouchers.view', 'voucher_detail': 'vouchers.view', 'voucher_reports': ('vouchers.view', 'vouchers.support'), 'voucher_card': 'vouchers.view', 'batches': 'vouchers.view', 'batch_detail': 'vouchers.view', 'plan_detail': ('vouchers.view', 'plans.manage'), 'plan_edit': 'plans.manage', 'plan_edit_preview': 'plans.manage', 'plan_rollout': ('vouchers.view', 'plans.manage'), 'plan_rollout_retry': 'plans.manage',
    'generate_vouchers': 'vouchers.create', 'single_voucher': 'vouchers.create', 'batch_assign': 'vouchers.create',
    'voucher_print': 'vouchers.create',
    'disable_voucher': 'vouchers.support', 'enable_voucher': 'vouchers.support', 'reset_mac': 'vouchers.support', 'voucher_fix': 'vouchers.support', 'voucher_fix_find': 'vouchers.support', 'voucher_first': 'vouchers.support',
    'active_users': ('vouchers.support', 'network.manage'), 'disconnect_user': ('vouchers.support', 'network.manage'),
    'missing_vouchers': ('vouchers.support', 'vouchers.create'), 'report_missing_vouchers': ('vouchers.support', 'vouchers.create'),
    'report_missing_batch': ('vouchers.support', 'vouchers.create'), 'resolve_missing_report': 'vouchers.support',
    'mark_voucher_missing': ('vouchers.support', 'vouchers.create'),
    'delete_expired': 'vouchers.manage',
    'voucher_delete': 'vouchers.manage', 'voucher_set_profile': 'vouchers.support', 'voucher_archive_now': 'vouchers.support', 'batch_health_action': 'vouchers.support', 'batch_plan_change': 'vouchers.manage', 'batch_plan_preview': 'vouchers.manage', 'voucher_plan_change': 'vouchers.manage', 'voucher_plan_preview': 'vouchers.manage', 'plan_swap_undo': 'vouchers.manage', 'change_voucher_code': 'vouchers.manage',
    'voucher_freeze': 'vouchers.support', 'voucher_time_point': 'vouchers.support', 'voucher_warn': 'vouchers.warn', 'voucher_rollback': 'vouchers.rollback', 'session_warn': 'vouchers.warn', 'vouchers_freeze': 'vouchers.manage', 'batch_freeze': 'vouchers.manage',
    'shared_resolve': 'vouchers.support', 'shared_settings': 'vouchers.manage', 'vouchers_delete': 'vouchers.manage', 'batch_delete': 'vouchers.manage',
    'voucher_bin': 'vouchers.view',
    'fup_new': 'network.manage', 'fup_edit': 'network.manage', 'fup_action': 'network.manage',
    **{n: ('vouchers.support', 'network.manage') for n in ('flow_lab', 'flow_lab_run', 'flow_lab_verdict', 'flow_live', 'flow_test', 'flow_line',
                                                                 'flow_speed', 'flow_speed_check', 'flow_speed_fix', 'flow_speed_lane')},
    'fup_lift': ('vouchers.support', 'network.manage'), 'fup_device': ('vouchers.support', 'network.manage'), 'fup_slowed': ('vouchers.support', 'network.manage'),
    'plans': 'plans.manage', 'plan_update': 'plans.manage', 'plan_delete': 'plans.manage', 'plan_move': 'plans.manage', 'plan_sale_lock': 'plans.manage', 'plan_fix_profile': 'plans.manage',
    'router_profiles': ('plans.manage', 'network.manage'), 'router_profile_import': 'plans.manage', 'profile_check_fix': 'plans.manage',
    'reports': 'reports.view', 'reports_data': 'reports.view', 'reports_export': 'reports.view',
    'finance': ('finance.view', 'finance.agents'), 'finance_export': ('finance.view', 'finance.agents'),
    'agent_detail': ('agents.view', 'finance.view'), 'agent_benefits': ('agents.view', 'finance.view', 'finance.agents'), 'agent_portal_rotate': ('agents.manage', 'finance.agents'), 'agent_order_plans': ('agents.manage', 'finance.agents'), 'agent_log_action': ('agents.manage', 'finance.agents', 'vouchers.create', 'vouchers.support'), 'agent_portal_phone': ('agents.manage', 'finance.agents'), 'agent_statement': ('agents.view', 'finance.view', 'finance.agents'),
    'batch_receipt': ('vouchers.view', 'vouchers.create'),
    # Members: seeing them = vouchers.view, creating = vouchers.create (checked in the view for POST),
    # password changes = voucher support, renewals take a payment = vouchers.create
    'members': ('vouchers.view', 'vouchers.create'), 'member_detail': ('vouchers.view', 'vouchers.create', 'vouchers.support'), 'member_support': 'vouchers.support', 'member_password': 'vouchers.support', 'member_renew': 'vouchers.create', 'member_fix_all': ('vouchers.create', 'vouchers.support'), 'member_push': ('vouchers.create', 'vouchers.support'),
    'voucher_live': ('vouchers.view', 'vouchers.create', 'vouchers.support'), 'member_to_voucher': 'vouchers.create', 'member_restore': 'vouchers.create',
    'finance_collection_add': 'finance.collect',
    'finance_sale_add': 'finance.manage', 'finance_sale_delete': 'finance.manage', 'finance_expense_add': 'finance.manage',
    'finance_expense_delete': 'finance.manage', 'finance_expense_repeat': 'finance.manage', 'finance_agent_save': 'finance.manage',
    'finance_book_missing': 'finance.manage', 'finance_settings': 'finance.manage',
    'settings': 'settings.manage', 'notifications': 'settings.manage', 'notifications_test': 'settings.manage', 'notifications_resend': 'settings.manage',
    'live_settings': 'settings.manage',
    'subscription_select': 'subscription.manage', 'subscription_free': 'subscription.manage', 'subscription_enterprise': 'subscription.manage',
    'team': 'team.manage', 'team_member_save': 'team.manage', 'team_member_action': 'team.manage',
    'team_pay_save': 'payroll.manage', 'payroll_pay': 'payroll.manage', 'payroll_pay_all': 'payroll.manage',
    'payroll_void': 'payroll.manage', 'payroll_payslip': 'payroll.manage',
    **{n: 'network.manage' for n in _NETWORK},
    **{n: 'studio.manage' for n in _STUDIO},
}

# Pages every signed-in member may open (their own account, help, read-only subscription status,
# and the live heartbeat that keeps router data and automatic sales recording fresh).
MEMBER_ALLOWED = {
    'go_voucher', 'go_device',
    'tracking', 'watch_save', 'tracking_action',   # anyone can track what they can open (the item is checked)
    'appliance_release', 'home', 'login', 'register', 'logout', 'verify_code', 'resend_code', 'cancel_verification',
    'trusted_devices', 'trusted_device_remove', 'trusted_devices_remove_all', 'support', 'subscription',
    'live_tick', 'account_password', 'support_guide',
    'my_pay', 'my_payslip',                        # each person sees only their own pay (the view checks)
    'page_presence_ping', 'page_presence_leave',   # who else is on a page: the view checks the page's own permission
    # live chat: everyone in a business can chat (the views check who may see which conversation)
    'chat_page', 'chat_state', 'chat_history', 'chat_send', 'chat_read', 'chat_direct', 'chat_settings', 'chat_support_action',
    # chat photos (7-day) and calls / screen sharing: the views check the conversation
    'chat_upload', 'chat_image', 'chat_voice_played', 'chat_call_page', 'chat_call_poll', 'chat_call_act',
    # Fit, the AI technician: every tool and action checks the person's own permissions (core/fit_tools.py, core/fit_actions.py)
    'fit_state', 'fit_ask', 'fit_action', 'fit_new', 'fit_settings', 'fit_look', 'fit_tours', 'fit_monitors_page', 'fit_monitor_toggle', 'fit_missions_page', 'fit_missions_data', 'fit_mission_op', 'fit_workspace', 'fit_workspace_data', 'fit_table', 'fit_table_data',
}

# Landing pages tried in order when a member opens a page they can't use (e.g. the dashboard after login).
LANDING_ORDER = ['dashboard', 'sales_daily', 'reports', 'finance', 'vouchers', 'generate_vouchers']


def role_permissions(role, extra=()):
    base = ROLES.get(role, ROLES['viewer'])[2]
    return frozenset(base) | ((frozenset(extra or ()) & ALL_PERMISSIONS) - NEVER_EXTRA)


def allowed(perms, url_name):
    """True/False for a mapped or always-allowed url name; None when the url isn't known."""
    if url_name in MEMBER_ALLOWED:
        return True
    need = URL_PERMS.get(url_name)
    if need is None:
        return None
    if isinstance(need, tuple):
        return any(p in perms for p in need)
    return need in perms


def landing_for(perms, role=None):
    if role in ROLES and allowed(perms, ROLES[role][3]):
        return ROLES[role][3]
    for name in LANDING_ORDER:
        if allowed(perms, name):
            return name
    return 'support'

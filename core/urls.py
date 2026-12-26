from django.urls import path
from . import views, views_business as vb, views_studio as vs, views_wan as vw, views_agents as va, views_auth
from . import ehs_designs
from . import ehs_fleet, ehs_hotfix, views_fleet as vfleet, views_ehs_store as vstore
from . import cdn_api, views_cdn as vcdn, views_easysign as vsign
from . import print_gps
from . import views_agent_benefits as vagb
from . import views_wan_doctor as vdoc

from . import views_help as vhelp
from . import views_ads, views_ports, views_live, views_traffic, views_missing, views_link
from . import appliance
from . import link_relay
from . import app_relay
from . import views_app_relay as var
from . import social_relay
from . import views_link_relay as vlr
from . import views_router_move as vmove
from . import views_server as vserver
from . import views_platform_staff as vpstaff
from . import views_team as vteam, views_platform as vp, views_detail as vdetail, views_bin as vbin, views_plan_lock as vplock, views_freeze as vfz
from . import views_rollback as vrb
from . import views_plan_swap as vps
from . import views_payroll as vpay
from . import views_fup as vfup
from . import views_bonanza as vbz
from . import views_portal_call as vpcall
from . import views_mobile as vmob
from . import views_mobile_vouchers as vmobv
from . import views_mobile_bin as vmobbin
from . import views_mobile_routers as vmobr
from . import views_mobile_lines as vmoblines
from . import views_mobile_cash as vmobcash
from . import views_mobile_reports as vmobrep
from . import views_instant as vinstant
from . import views_plan_edit as vplanedit
from . import views_member_convert as vmconv
from . import views_router_schedules as vrsched
from . import views_sharing as vshare
from . import views_tracking as vtrack
from . import views_agent_portal as vap
from . import views_go as vgo
from . import views_apps as vapps
from . import views_profiles as vprof
from . import views_chat as vchat
from . import views_members as vmem
from . import views_member_detail as vmd
from . import views_wifi_lock as vwl
from . import page_presence as ppres
from . import views_topology as vtopo
from . import views_geo as vgeo
from . import views_security_fixes as vsecfix
from . import views_nettools as vnt
from . import views_router_cleanup as vrc
from . import router_file_copy as rfcopy
from . import router_restore as rrest
from . import online_portal as oportal
from . import voucher_ready as vready
from . import views_fit as vfit
from . import views_clock as vclock
from . import views_unstick as vunstick
from . import views_flow as vflow

urlpatterns = [
    path('tracking/',vtrack.tracking_list,name='tracking'), path('tracking/save/',vtrack.watch_save,name='watch_save'), path('tracking/<int:pk>/',vtrack.tracking_action,name='tracking_action'),
    path('ag/<str:token>/',vap.agent_portal,name='agent_portal'), path('ag/<str:token>/help/',vap.agent_portal_help,name='agent_portal_help'), path('ag/<str:token>/order/',vap.agent_portal_order,name='agent_portal_order'),
    path('go/voucher/<str:code>/',vgo.go_voucher,name='go_voucher'), path('go/device/<str:mac>/',vgo.go_device,name='go_device'),
    path('traffic/apps/',vapps.app_control,name='app_control'), path('traffic/apps/save/',vapps.app_rule_save,name='app_rule_save'),
    path('traffic/apps/do/',vapps.app_rule_action,name='app_rule_global'), path('traffic/apps/<int:pk>/',vapps.app_rule_action,name='app_rule_action'),
    path('routers/profiles/',vprof.router_profiles,name='router_profiles'), path('routers/profiles/check/',vprof.profile_check_fix,name='profile_check_fix'), path('routers/<int:pk>/profiles/import/',vprof.router_profile_import,name='router_profile_import'),
    path('chat/',vchat.chat_page,name='chat_page'), path('chat/state/',vchat.chat_state,name='chat_state'),
    path('chat/t/<int:pk>/',vchat.chat_history,name='chat_history'), path('chat/send/',vchat.chat_send,name='chat_send'), path('chat/message/',vchat.chat_message,name='chat_message'),
    path('chat/read/',vchat.chat_read,name='chat_read'), path('chat/direct/',vchat.chat_direct,name='chat_direct'),
    path('chat/upload/',vchat.chat_upload,name='chat_upload'), path('chat/img/<int:pk>/',vchat.chat_image,name='chat_image'), path('chat/img/<int:pk>/played/',vchat.chat_voice_played,name='chat_voice_played'),
    path('chat/call/',vchat.chat_call_page,name='chat_call_page'), path('chat/call/poll/',vchat.chat_call_poll,name='chat_call_poll'),
    path('chat/call/act/',vchat.chat_call_act,name='chat_call_act'),
    path('chat/settings/',vchat.chat_settings,name='chat_settings'), path('chat/support/',vchat.chat_support_action,name='chat_support_action'),
    path('platform/support-team/',vchat.platform_support_team,name='platform_support_team'),
    path('bonanza/',vbz.bonanza_list,name='bonanza_list'), path('bonanza/new/',vbz.bonanza_edit,name='bonanza_new'),
    path('bonanza/<int:pk>/',vbz.bonanza_edit,name='bonanza_edit'), path('bonanza/<int:pk>/status/',vbz.bonanza_status,name='bonanza_status'),
    path('bonanza/<int:pk>/winners/',vbz.bonanza_spins,name='bonanza_spins'), path('bonanza/payout/<int:pk>/',vbz.bonanza_payout,name='bonanza_payout'),
    path('b/<slug:slug>/',vbz.bonanza_public,name='bonanza_public'), path('b/<slug:slug>/check/',vbz.bonanza_check,name='bonanza_check'),
    path('b/<slug:slug>/spin/',vbz.bonanza_spin,name='bonanza_spin'),
    path('',views.home,name='home'), path('register/',views_auth.register,name='register'), path('login/',views_auth.login_view,name='login'), path('verify/',views_auth.verify_code,name='verify_code'), path('verify/resend/',views_auth.resend_code,name='resend_code'), path('verify/cancel/',views_auth.cancel_verification,name='cancel_verification'), path('account/devices/',views_auth.trusted_devices,name='trusted_devices'), path('account/devices/remove/',views_auth.trusted_device_remove,name='trusted_devices_remove_all'), path('account/devices/<int:pk>/remove/',views_auth.trusted_device_remove,name='trusted_device_remove'), path('logout/',views.logout_view,name='logout'),
    path('dashboard/',views.dashboard,name='dashboard'), path('subscription/',views.subscription,name='subscription'), path('subscription/select/<str:code>/',views.subscription_select,name='subscription_select'), path('subscription/free/',views.subscription_free,name='subscription_free'), path('subscription/enterprise/',views.subscription_enterprise,name='subscription_enterprise'),
    path('vouchers/',views.vouchers,name='vouchers'), path('vouchers/generate/',views.generate_vouchers,name='generate_vouchers'), path('vouchers/<int:pk>/',views.voucher_detail,name='voucher_detail'), path('vouchers/<int:pk>/disable/',views.disable_voucher,name='disable_voucher'), path('vouchers/<int:pk>/enable/',views.enable_voucher,name='enable_voucher'), path('vouchers/<int:pk>/reset-mac/',views.reset_mac,name='reset_mac'), path('vouchers/<int:pk>/fix/',vunstick.voucher_fix,name='voucher_fix'), path('vouchers/fix/find/',vunstick.voucher_fix_find,name='voucher_fix_find'), path('vouchers/<int:pk>/first/',vunstick.voucher_first,name='voucher_first'), path('vouchers/delete-expired/',views.delete_expired,name='delete_expired'),
    path('vouchers/<int:pk>/delete/',vbin.voucher_delete,name='voucher_delete'), path('vouchers/<int:pk>/profile/',vbin.voucher_set_profile,name='voucher_set_profile'), path('vouchers/<int:pk>/archive/',vbin.voucher_archive_now,name='voucher_archive_now'), path('vouchers/<int:pk>/change-code/',views.change_voucher_code,name='change_voucher_code'), path('vouchers/<int:pk>/warn/',vfz.voucher_warn,name='voucher_warn'), path('vouchers/<int:pk>/rollback/',vrb.voucher_rollback,name='voucher_rollback'), path('active-users/warn/',vfz.session_warn,name='session_warn'), path('vouchers/<int:pk>/freeze/',vfz.voucher_freeze,name='voucher_freeze'), path('vouchers/<int:pk>/time-point/',vfz.voucher_time_point,name='voucher_time_point'), path('vouchers/freeze/',vfz.vouchers_freeze,name='vouchers_freeze'), path('batches/<int:pk>/freeze/',vfz.batch_freeze,name='batch_freeze'), path('vouchers/delete/',vbin.vouchers_delete,name='vouchers_delete'),
    path('batches/<int:pk>/delete/',vbin.batch_delete,name='batch_delete'), path('bin/',vbin.voucher_bin,name='voucher_bin'),
    path('batches/',views.batches,name='batches'), path('plans/',views.plans,name='plans'), path('plans/<int:pk>/update/',views.plan_update,name='plan_update'), path('plans/<int:pk>/delete/',vbin.plan_delete,name='plan_delete'), path('plans/<int:pk>/move/',vbin.plan_move,name='plan_move'), path('plans/<int:pk>/lock/',vplock.plan_sale_lock,name='plan_sale_lock'),
    path('routers/<int:pk>/move/',vmove.router_move,name='router_move'), path('routers/<int:pk>/move/preview/',vmove.router_move_preview,name='router_move_preview'),
    path('routers/',views.routers,name='routers'), path('routers/agent/register/',views_link.router_agent_register,name='router_agent_register'), path('routers/inventory/',views.router_inventory,name='router_inventory'), path('routers/sync-all/',views.routers_sync_all,name='routers_sync_all'), path('routers/sync-status/',views.router_sync_status,name='router_sync_status'),
    path('routers/<int:pk>/sync/',views.router_sync,name='router_sync'), path('routers/<int:pk>/test/',views_link.router_test,name='router_test'), path('routers/<int:pk>/delete/',views.router_delete,name='router_delete'),
    path('routers/<int:pk>/control/',views.router_control,name='router_control'), path('routers/<int:pk>/cleanup/scan/',vrc.router_cleanup_scan,name='router_cleanup_scan'), path('routers/<int:pk>/cleanup/clean/',vrc.router_cleanup_clean,name='router_cleanup_clean'), path('routers/<int:pk>/cleanup/<int:job_id>/',vrc.router_cleanup_job,name='router_cleanup_job'), path('routers/<int:pk>/cleanup/copy/',vrc.router_cleanup_copy,name='router_cleanup_copy'), path('routers/<int:pk>/cleanup/<int:job_id>/download/',vrc.router_cleanup_download,name='router_cleanup_download'), path('api/router-files/<int:job_id>/upload/',rfcopy.upload,name='router_file_upload'), path('api/router-restore/<int:pk>/file/',rrest.router_file,name='router_restore_file'), path('api/router-restore/<int:pk>/report/',rrest.router_report,name='router_restore_report'), path('routers/<int:pk>/restore/upload/',rrest.restore_upload,name='router_restore_upload'), path('routers/<int:pk>/restore/prepare/',rrest.restore_prepare,name='router_restore_prepare'), path('routers/<int:pk>/restore/<int:rid>/start/',rrest.restore_start,name='router_restore_start'), path('routers/<int:pk>/restore/<int:rid>/',rrest.restore_status,name='router_restore_status'), path('routers/<int:pk>/restore/helper/',rrest.restore_helper,name='router_restore_helper'), path('routers/<int:pk>/control/refresh/',views.router_config_refresh,name='router_config_refresh'),
    path('routers/<int:pk>/control/resource/',views.router_resource_api,name='router_resource_api'), path('routers/<int:pk>/control/apply/',views.router_config_apply,name='router_config_apply'),
    path('routers/<int:pk>/control/interface-role/',views.router_interface_role,name='router_interface_role'), path('routers/<int:pk>/wan-name/',views.router_wan_name,name='router_wan_name'), path('routers/<int:pk>/control/recipe/',views.router_quick_recipe,name='router_quick_recipe'),
    path('routers/<int:pk>/telemetry/',views.router_telemetry,name='router_telemetry'),
    path('active-users/',views.active_users,name='active_users'), path('active-users/disconnect/',views.disconnect_user,name='disconnect_user'), path('ip-bindings/',views_live.ip_bindings,name='ip_bindings'), path('ip-bindings/data/',views_live.ip_bindings_data,name='ip_bindings_data'), path('ip-bindings/set/',views_live.ip_binding_set,name='ip_binding_set'), path('ip-bindings/action/',views.ip_binding_action,name='ip_binding_action'),
    path('topology/',views.topology,name='topology'), path('topology/graph/',views.topology_graph,name='topology_graph'), path('topology/live/',views.topology_live,name='topology_live'), path('topology/refresh/<int:pk>/',views.topology_refresh,name='topology_refresh'), path('security/',views.security,name='security'), path('security/sticky/',views.security_sticky,name='security_sticky'), path('security/internet-sharing/',vshare.sharing_save,name='sharing_save'), path('security/internet-sharing/<int:pk>/',vshare.sharing_case,name='sharing_case'), path('security/internet-sharing/trust/<int:pk>/remove/',vshare.sharing_trust_remove,name='sharing_trust_remove'), path('security/ack/',views.security_ack,name='security_ack'), path('security/rescan/<int:pk>/',views.security_rescan,name='security_rescan'), path('security/fix/<int:pk>/',views.security_fix,name='security_fix'), path('settings/',views.settings_view,name='settings'), path('support/',views.support,name='support'),
    # Internet lines (multi-WAN designer)
    path('routers/<int:pk>/internet/',vw.wan_designer,name='wan_designer'), path('routers/<int:pk>/internet/detect/',vw.wan_detect,name='wan_detect'),
    path('routers/<int:pk>/internet/preview/',vw.wan_preview,name='wan_preview'), path('routers/<int:pk>/internet/apply/',vw.wan_apply,name='wan_apply'),
    path('routers/<int:pk>/internet/confirm/',vw.wan_confirm,name='wan_confirm'), path('routers/<int:pk>/internet/undo/',vw.wan_undo,name='wan_undo'),
    path('routers/<int:pk>/internet/status/',vw.wan_status,name='wan_status'), path('routers/<int:pk>/internet/script/',vw.wan_script,name='wan_script'),
    # Internet Doctor: checks every line from the router and fixes "modem answers, internet doesn't" (core/wan_doctor.py)
    path('routers/<int:pk>/internet/doctor/',vdoc.doctor_status,name='wan_doctor_status'), path('routers/<int:pk>/internet/doctor/check/',vdoc.doctor_check,name='wan_doctor_check'),
    path('routers/<int:pk>/internet/doctor/install/',vdoc.doctor_install,name='wan_doctor_install'), path('routers/<int:pk>/internet/doctor/remove/',vdoc.doctor_remove,name='wan_doctor_remove'),
    path('routers/<int:pk>/internet/doctor/fix/',vdoc.doctor_fix,name='wan_doctor_fix'), path('routers/<int:pk>/internet/doctor/script/',vdoc.doctor_script,name='wan_doctor_script'),
    # Agents, agent batches and one-off vouchers
    path('vouchers/single/',va.single_voucher,name='single_voucher'), path('vouchers/<int:pk>/card/',va.voucher_card,name='voucher_card'),
    path('batches/<int:pk>/assign/',va.batch_assign,name='batch_assign'), path('finance/agents/<int:pk>/',va.agent_detail,name='agent_detail'), path('finance/agents/<int:pk>/benefits/',vagb.agent_benefits,name='agent_benefits'), path('finance/agents/<int:pk>/qr/',va.agent_portal_rotate,name='agent_portal_rotate'), path('finance/agents/<int:pk>/log/',va.agent_log_action,name='agent_log_action'), path('finance/agents/<int:pk>/order-plans/',va.agent_order_plans,name='agent_order_plans'), path('finance/agents/<int:pk>/checker-phone/',va.agent_portal_phone,name='agent_portal_phone'),
    # Finance
    path('finance/',vb.finance,name='finance'), path('finance/sale/',vb.finance_sale_add,name='finance_sale_add'), path('finance/sale/<int:pk>/void/',vb.finance_sale_delete,name='finance_sale_delete'),
    path('finance/expense/',vb.finance_expense_add,name='finance_expense_add'), path('finance/expense/<int:pk>/delete/',vb.finance_expense_delete,name='finance_expense_delete'),
    path('finance/expense/repeat/',vb.finance_expense_repeat,name='finance_expense_repeat'), path('finance/agent/',vb.finance_agent_save,name='finance_agent_save'),
    path('finance/collection/',vb.finance_collection_add,name='finance_collection_add'), path('finance/settings/',vb.finance_settings,name='finance_settings'),
    path('finance/export/',vb.finance_export,name='finance_export'),
    # Reports
    path('reports/',vb.reports,name='reports'), path('reports/data/',vb.reports_data,name='reports_data'), path('reports/export/',vb.reports_export,name='reports_export'),
    # Studios
    # The TapTap mobile app (core/views_mobile.py; chat, calls and Fit use the website's own /chat/ and /fit/ endpoints)
    path('api/mobile/v1/auth/login/',vmob.auth_login,name='mobile_auth_login'), path('api/mobile/v1/auth/verify/',vmob.auth_verify,name='mobile_auth_verify'),
    path('api/mobile/v1/auth/resend/',vmob.auth_resend,name='mobile_auth_resend'), path('api/mobile/v1/auth/logout/',vmob.auth_logout,name='mobile_auth_logout'),
    path('api/mobile/v1/me/',vmob.me,name='mobile_me'), path('api/mobile/v1/business/',vmob.business,name='mobile_business'),
    path('api/mobile/v1/push/',vmob.push,name='mobile_push'), path('api/mobile/v1/business/leave/',vmob.business_leave,name='mobile_business_leave'), path('api/mobile/v1/home/',vmob.home,name='mobile_home'),
    path('api/mobile/v1/sync/',vmob.sync,name='mobile_sync'),
    path('api/mobile/v1/sales/',vmob.sales,name='mobile_sales'), path('api/mobile/v1/complaints/',vmob.complaints,name='mobile_complaints'),
    path('api/mobile/v1/complaints/<int:pk>/',vmob.complaint_act,name='mobile_complaint_act'),
    path('api/mobile/v1/customer-calls/',vmob.customer_calls,name='mobile_customer_calls'), path('api/mobile/v1/devices/',vmob.devices,name='mobile_devices'),
    path('api/mobile/v1/notifications/',vmob.notifications,name='mobile_notifications'),
    # agents and their cash (core/views_mobile_cash.py) · the app reporting crashes and call quality (core/views_mobile_reports.py)
    path('api/mobile/v1/agents/',vmobcash.agents,name='mobile_agents'), path('api/mobile/v1/agents/<int:pk>/',vmobcash.agent,name='mobile_agent'),
    path('api/mobile/v1/agents/<int:pk>/collect/',vmobcash.collect,name='mobile_agent_collect'),
    path('api/mobile/v1/collections/<int:pk>/',vmobcash.collection,name='mobile_collection'),
    path('api/mobile/v1/reports/',vmobrep.reports,name='mobile_reports'),
    path('api/mobile/v1/routers/',vmobr.routers,name='mobile_routers'), path('api/mobile/v1/routers/<int:pk>/',vmobr.router,name='mobile_router'),
    path('api/mobile/v1/routers/<int:pk>/move/',vmobr.router_move,name='mobile_router_move'),
    path('api/mobile/v1/routers/<int:pk>/lines/',vmoblines.lines,name='mobile_router_lines'),
    path('api/mobile/v1/routers/<int:pk>/lines/live/',vmoblines.lines_live,name='mobile_router_lines_live'),
    path('api/mobile/v1/routers/<int:pk>/lines/tests/',vmoblines.lines_tests,name='mobile_router_lines_tests'),
    path('api/mobile/v1/routers/<int:pk>/lines/main/',vmoblines.lines_main,name='mobile_router_lines_main'),
    path('api/mobile/v1/schedules/',vrsched.mobile,name='mobile_router_schedules'),
    path('routers/schedules/',vrsched.router_schedules,name='router_schedules'), path('routers/schedules/save/',vrsched.router_schedule_save,name='router_schedule_save'),
    path('routers/schedules/action/',vrsched.router_schedule_action,name='router_schedule_action'),
    path('api/mobile/v1/vouchers/',vmobv.vouchers,name='mobile_vouchers'), path('api/mobile/v1/vouchers/new/',vmobv.new,name='mobile_vouchers_new'),
    path('api/mobile/v1/vouchers/<int:pk>/',vmobv.voucher,name='mobile_voucher'), path('api/mobile/v1/batches/',vmobv.batches,name='mobile_batches'), path('api/mobile/v1/vouchers/delete/',vmobbin.vouchers_delete,name='mobile_vouchers_delete'), path('api/mobile/v1/batches/<int:pk>/delete/',vmobbin.batch_delete,name='mobile_batch_delete'), path('api/mobile/v1/bin/',vmobbin.bin_list,name='mobile_bin'),
    path('studio/portal/calls/',vpcall.portal_call_settings,name='portal_call_settings'), path('studio/portal/calls/live/',vpcall.portal_call_live,name='portal_call_live'), path('p/<slug:slug>/call/',vpcall.portal_call_page,name='portal_call_page'), path('p/<slug:slug>/call/api/',vpcall.portal_call_api,name='portal_call_api'), path('p/<slug:slug>/call/voice/',vpcall.portal_call_voice,name='portal_call_voice'),
    path('studio/portal/',vs.portal_studio,name='portal_studio'), path('studio/portal/<int:pk>/',vs.portal_editor,name='portal_editor'),
    path('studio/portal/<int:pk>/action/',vs.portal_action,name='portal_action'), path('studio/portal/<int:pk>/export/',vs.portal_export,name='portal_export'),
    path('studio/vouchers/',vs.voucher_designs,name='voucher_designs'), path('studio/vouchers/<int:pk>/',vs.voucher_design_editor,name='voucher_design_editor'),
    path('studio/vouchers/<int:pk>/action/',vs.voucher_design_action,name='voucher_design_action'), path('studio/vouchers/print/',vs.voucher_print,name='voucher_print'),
    # Public customer portal
    path('p/router-files/<str:token>/<str:name>.html',vs.portal_router_file,name='portal_router_file'), path('p/ehs-files/<str:token>/voucher-designs.json',ehs_designs.designs_file,name='ehs_designs_file'), path('studio/portal/deploy/',vs.portal_deploy,name='portal_deploy'), path('studio/portal/deploy/status/',vs.portal_deploy_status,name='portal_deploy_status'), path('p/clock.json',oportal.clock,name='portal_clock'), path('p/gps/',print_gps.gps_helper,name='print_gps'), path('p/<slug:slug>/',vs.portal_public,name='portal_public'), path('p/<slug:slug>/check/',vs.portal_check,name='portal_check'), path('p/<slug:slug>/ready/',vready.portal_ready,name='portal_ready'), path('p/<slug:slug>/heal/',vready.portal_heal,name='portal_heal'), path('p/<slug:slug>/go/',oportal.online_page,name='portal_online'), path('p/<slug:slug>/login',oportal.online_login,name='portal_online_login'), path('p/<slug:slug>/login/',oportal.online_login), path('p/<slug:slug>/report/',oportal.online_report,name='portal_online_report'), path('vouchers/reports/',oportal.voucher_reports,name='voucher_reports'), path('studio/portal/<int:pk>/qr/',oportal.portal_qr,name='portal_qr'), path('studio/portal/online-signin/prepare/',oportal.prepare_routers,name='portal_online_prepare'),
    path('api/business/<int:business_id>/subscription-warning/',views.api_subscription_warning,name='api_subscription_warning'), path('api/voucher/login/',views.api_voucher_login,name='api_voucher_login'),
    path('ads/',views_ads.ads,name='ads'), path('ads/save/',views_ads.ad_save,name='ad_save'), path('ads/<int:pk>/action/',views_ads.ad_action,name='ad_action'),
    path('p/ad/<int:pk>/seen/',views_ads.ad_seen,name='ad_seen'), path('p/ad/<int:pk>/go/',views_ads.ad_go,name='ad_go'),
    path('p/device/<slug:slug>/',views_ads.device_beacon,name='device_beacon'), path('p/<slug:slug>/state/',views_ads.portal_state,name='portal_state'), path('p/<slug:slug>/accept/',views_ads.portal_accept,name='portal_accept'), path('devices/shared/<int:pk>/resolve/',views_ads.shared_resolve,name='shared_resolve'), path('devices/shared/settings/',views_ads.shared_settings,name='shared_settings'),
    path('devices/',views_ads.devices,name='devices'), path('devices/<int:pk>/',views_ads.device_detail,name='device_detail'), path('devices/<int:pk>/action/',views_ads.device_action,name='device_action'),
    path('routers/<int:pk>/port/',views_ports.router_port,name='router_port'), path('routers/<int:pk>/port/action/',views_ports.port_action,name='port_action'), path('routers/<int:pk>/reboot/',views_ports.router_reboot,name='router_reboot'), path('routers/<int:pk>/backups/',views_ports.router_backups,name='router_backups'), path('routers/<int:pk>/backups/<int:bid>/download/',views_ports.router_backup_download,name='router_backup_download'),
    path('live/tick/',views_live.live_tick,name='live_tick'), path('live/now/',views_live.live_now,name='live_now'), path('live/settings/',views_live.live_settings,name='live_settings'),
    path('security/incident/<int:pk>/fix/',views_live.incident_fix,name='incident_fix'), path('security/incident/<int:pk>/ignore/',views_live.incident_ignore,name='incident_ignore'),
    path('security/incidents/fix-all/',views_live.incident_fix_all,name='incident_fix_all'),
    path('finance/book-missing/',views_live.finance_book_missing,name='finance_book_missing'),
    path('traffic/',views_traffic.traffic,name='traffic'), path('traffic/now/',views_traffic.traffic_now,name='traffic_now'), path('traffic/cdn/',views_traffic.traffic_cdn,name='traffic_cdn'), path('traffic/data/',views_traffic.traffic_data,name='traffic_data'),
    path('topology/node-devices/',views_traffic.node_devices,name='node_devices'), path('alerts/device/',views_traffic.device_alert_toggle,name='device_alert_toggle'),
    path('alerts/',views_traffic.alerts,name='alerts'), path('alerts/rule/',views_traffic.alert_rule_save,name='alert_rule_save'),
    path('alerts/rule/<int:pk>/',views_traffic.alert_rule_action,name='alert_rule_action'), path('alerts/read/',views_traffic.alerts_read,name='alerts_read'), path('alerts/business/',views_traffic.event_rule_save,name='event_rule_save'), path('alerts/business/add/',views_traffic.event_rule_action,name='event_rule_preset'), path('alerts/business/<int:pk>/',views_traffic.event_rule_action,name='event_rule_action'),
    path('vouchers/<int:pk>/missing/',views_missing.mark_voucher_missing,name='mark_voucher_missing'),
    path('vouchers/missing/',views_missing.missing_vouchers,name='missing_vouchers'),
    path('vouchers/missing/report/',views_missing.report_missing_vouchers,name='report_missing_vouchers'),
    path('vouchers/missing/<int:pk>/resolve/',views_missing.resolve_missing_report,name='resolve_missing_report'),
    path('batches/<int:pk>/missing/report/',views_missing.report_missing_batch,name='report_missing_batch'),
    path('api/appliance/v1/login',appliance.api_login,name='appliance_login'), path('api/appliance/v1/resend',appliance.api_resend,name='appliance_resend'),
    path('api/appliance/v1/verify',appliance.api_verify,name='appliance_verify'), path('api/appliance/v1/release-request',appliance.api_release_request,name='appliance_release_request'),
    path('api/appliance/v1/status',appliance.api_status,name='appliance_status'), path('api/appliance/v1/disconnect',appliance.api_disconnect,name='appliance_disconnect'),
    path('appliance/release/<str:token>/',appliance.release_page,name='appliance_release'),
    path('api/appliance/v1/link-relay/alloc',link_relay.api_alloc,name='link_relay_alloc'), path('api/appliance/v1/link-relay/release',link_relay.api_release,name='link_relay_release'),
    path('api/appliance/v1/link-relay/health',link_relay.api_health,name='link_relay_health'),
    path('api/appliance/v1/app-relay/sites',app_relay.api_sites,name='app_relay_sites'), path('api/appliance/v1/app-relay/open',app_relay.api_open,name='app_relay_open'),
    path('gw/<slug:slug>/',app_relay.door,name='app_relay_door_root'), path('gw/<slug:slug>/<path:rest>',app_relay.door,name='app_relay_door'),
    path('platform/app-relay/',var.app_relay,name='platform_app_relay'),
    path('api/appliance/v1/social-relay/hello',social_relay.api_hello,name='social_relay_hello'), path('api/appliance/v1/social-relay/blocks',social_relay.api_blocks,name='social_relay_blocks'),
    path('api/appliance/v1/social-relay/networks',social_relay.api_networks,name='social_relay_networks'),
    path('api/agent/v1/poll',views_link.agent_poll,name='agent_poll'), path('api/agent/v1/ack',views_link.agent_ack,name='agent_ack'),
    path('api/agent/v1/inventory',views_link.agent_inventory,name='agent_inventory'), path('api/agent/v1/probe',views_link.agent_probe,name='agent_probe'), path('api/agent/v1/nettest',views_link.agent_nettest,name='agent_nettest'), path('api/agent/v1/cleanup',views_link.agent_cleanup,name='agent_cleanup'), path('api/agent/v1/hello',views_link.agent_hello,name='agent_hello'), path('api/agent/v1/clock',vclock.agent_clock,name='agent_clock'),
    path('routers/<int:pk>/link/',views_link.router_link,name='router_link'), path('routers/<int:pk>/link/action/',views_link.router_link_action,name='router_link_action'),
    path('routers/<int:pk>/link/status/',views_link.router_link_status,name='router_link_status'),
    path('notifications/',views_link.notifications,name='notifications'), path('notifications/test/',views_link.notifications_test,name='notifications_test'), path('notifications/resend/',views_link.notifications_resend,name='notifications_resend'),
    path('n/off/<str:token>/',views_link.notifications_off,name='notifications_off'),
    path('n/me/<str:token>/',views_link.notifications_me_off,name='notifications_me_off'),
    # Team accounts, daily sales and own password
    path('team/',vteam.team,name='team'), path('team/save/',vteam.team_member_save,name='team_member_save'),
    path('team/<int:pk>/action/',vteam.team_member_action,name='team_member_action'), path('team/leave/<int:business_id>/',vteam.team_leave,name='team_leave'),
    # Staff pay: terms on the Team page, payments from Finance → Payroll, payslips and My pay
    path('team/pay/',vpay.team_pay_save,name='team_pay_save'),
    path('finance/payroll/pay/',vpay.payroll_pay,name='payroll_pay'), path('finance/payroll/pay-all/',vpay.payroll_pay_all,name='payroll_pay_all'),
    path('finance/payroll/<int:pk>/void/',vpay.payroll_void,name='payroll_void'),
    path('finance/payroll/payslip/<int:member_pk>/<str:month>/',vpay.payroll_payslip,name='payroll_payslip'),
    path('my-pay/',vpay.my_pay,name='my_pay'), path('my-pay/<str:month>/',vpay.my_payslip,name='my_payslip'),
    path('sales/today/',vteam.sales_daily,name='sales_daily'), path('account/password/',vteam.account_password,name='account_password'),
    # Platform console (app owner / superusers)
    path('platform/',vp.overview,name='platform_overview'), path('platform/inbox/',vpstaff.inbox,name='platform_inbox'),
    path('platform/account/',vpstaff.account,name='platform_account'), path('platform/accounts/',vpstaff.accounts,name='platform_accounts'),
    path('welcome/<str:uid>/<str:token>/',vpstaff.welcome,name='staff_welcome'), path('platform/businesses/',vp.businesses,name='platform_businesses'),
    path('platform/businesses/<int:pk>/',vp.business_detail,name='platform_business'),
    path('platform/businesses/<int:pk>/action/',vp.business_action,name='platform_business_action'),
    path('platform/subscriptions/',vp.subscriptions,name='platform_subscriptions'),
    path('platform/pricing/',vp.pricing_page,name='platform_pricing'),
    path('platform/subscriptions/<int:pk>/action/',vp.sub_action,name='platform_sub_action'),
    path('platform/audit/',vp.audit_log,name='platform_audit'), path('platform/traffic/',vp.traffic,name='platform_traffic'), path('platform/view-as/stop/',vp.view_as_stop,name='platform_view_as_stop'),
    # Platform › Server: the Debian host and its Docker containers (core/views_server.py, tools/hostmon)
    path('platform/server/',vserver.server,name='platform_server'),
    path('platform/boxes/',vfleet.boxes,name='platform_boxes'), path('platform/boxes/api/',vfleet.boxes_api,name='platform_boxes_api'),
    path('platform/boxes/modules/',vstore.modules,name='platform_ehs_modules'), path('platform/boxes/orders/',vstore.orders,name='platform_ehs_orders'),
    path('platform/boxes/releases/',vstore.releases,name='platform_ehs_releases'), path('platform/boxes/releases/<str:sha>/',vstore.release,name='platform_ehs_release'),
    path('ehs/order/<str:ref>/',vstore.order_page,name='ehs_order_page'),
    path('platform/boxes/<int:pk>/',vfleet.box_detail,name='platform_box'),
    path('platform/boxes/help/',vfleet.box_help_list,name='platform_box_help_list'), path('platform/boxes/help/<str:ref>/',vfleet.box_help,name='platform_box_help'),
    path('api/fleet/v1/checkin',ehs_fleet.api_checkin,name='fleet_checkin'),
    path('api/fleet/v1/lifeline',ehs_hotfix.api_lifeline,name='fleet_lifeline'),
    path('platform/boxes/installs/',vfleet.installs,name='platform_box_installs'),
    path('platform/boxes/installs/<int:pk>/',vfleet.install_detail,name='platform_box_install'),
    # TapTap CDN (core/cdn.py): boxes lend space, TapTap routes; partners publish
    path('platform/boxes/cdn/',vcdn.cdn,name='platform_cdn'),
    path('api/cdn/v1/sync',cdn_api.api_sync,name='cdn_sync'), path('api/cdn/v1/sources',cdn_api.api_sources,name='cdn_sources'),
    path('api/cdn/v1/release/<str:sha>',cdn_api.api_release,name='cdn_release'),
    path('api/cdn/v1/partner/objects',cdn_api.api_partner_objects,name='cdn_partner_objects'),
    path('api/cdn/v1/partner/usage',cdn_api.api_partner_usage,name='cdn_partner_usage'),
    path('cdn/get/<str:oid>/<path:name>',cdn_api.cdn_get,name='cdn_get'), path('cdn/get/<str:oid>',cdn_api.cdn_get,name='cdn_get_bare'),
    path('cdn/origin/<int:pk>/<path:name>',cdn_api.cdn_origin,name='cdn_origin'),
    # EasySign (core/easysign.py): boxes witness each other's signing ledgers; anybody checks a signed PDF
    path('platform/boxes/easysign/',vsign.platform,name='platform_easysign'),
    path('api/easysign/v1/sync',vsign.api_sync,name='easysign_sync'),
    path('easysign/verify/',vsign.verify,name='easysign_verify'), path('easysign/verify/<str:ref>/',vsign.verify_ref,name='easysign_verify_ref'),
    path('platform/link-relay/',vlr.link_relay,name='platform_link_relay'), path('platform/link-relay/api/',vlr.link_relay_api,name='platform_link_relay_api'),
    path('platform/link-relay/<int:pk>/release/',vlr.link_relay_release,name='platform_link_relay_release'),
    path('platform/server/api/tasks/reset/',vserver.server_tasks_reset,name='platform_server_tasks_reset'),
    path('platform/server/app/',vmobrep.platform_app_health,name='platform_app_health'),
    path('platform/server/app/<int:pk>/',vmobrep.platform_app_report,name='platform_app_report'),
    path('platform/server/disk/',vserver.disk_status,name='platform_disk_status'),
    path('platform/server/disk/biggest/',vserver.disk_biggest,name='platform_disk_biggest'),
    path('platform/server/disk/clean/',vserver.disk_clean,name='platform_disk_clean'),
    path('platform/server/disk/auto/',vserver.disk_auto,name='platform_disk_auto'),
    path('platform/server/disk/trash/',vserver.disk_trash,name='platform_disk_trash'),
    path('platform/server/api/<slug:kind>/',vserver.server_api,name='platform_server_api'),
    # Platform › Server › Backups (core/server_backup.py, tools/backup)
    path('platform/server/backups/status/',vserver.backup_status,name='platform_backup_status'),
    path('platform/server/backups/create/',vserver.backup_create,name='platform_backup_create'),
    path('platform/server/backups/jobs/<slug:job_id>/',vserver.backup_job,name='platform_backup_job'),
    path('platform/server/backups/file/<str:name>/<slug:action>/',vserver.backup_file,name='platform_backup_file'),
    path('platform/server/backups/db/<slug:name>/<slug:action>/',vserver.backup_database,name='platform_backup_database'),
    path('platform/server/backups/upload/<slug:upload_id>/',vserver.backup_upload,name='platform_backup_upload'),
    path('platform/server/backups/upload/<slug:upload_id>/finish/',vserver.backup_upload_finish,name='platform_backup_upload_finish'),
    # Batch and plan details (summary + scrollable voucher lists)
    path('batches/<int:pk>/',vdetail.batch_detail,name='batch_detail'), path('plans/<int:pk>/',vdetail.plan_detail,name='plan_detail'), path('plans/<int:pk>/edit/',vplanedit.plan_edit,name='plan_edit'), path('plans/<int:pk>/edit/preview/',vplanedit.plan_edit_preview,name='plan_edit_preview'), path('plans/<int:pk>/rollout/',vplanedit.plan_rollout,name='plan_rollout'), path('plans/<int:pk>/rollout/retry/',vplanedit.plan_rollout_retry,name='plan_rollout_retry'),
    # Fair usage (data speed steps), managed from the Security Center
    path('security/fair-usage/slowed/',vfup.fup_slowed,name='fup_slowed'), path('security/fair-usage/new/',vfup.fup_edit,name='fup_new'), path('security/fair-usage/<int:pk>/',vfup.fup_edit,name='fup_edit'),
    path('security/fair-usage/<int:pk>/action/',vfup.fup_action,name='fup_action'), path('vouchers/<int:pk>/fair-usage/',vfup.fup_lift,name='fup_lift'), path('vouchers/<int:pk>/fair-usage/device/',vfup.fup_device,name='fup_device'),
    # Support › Help Center guides
    path('support/guides/<slug:slug>/',vhelp.support_guide,name='support_guide'),
    # Members (username + password logins), agent cash-flow statements, batch receipts
    path('members/wifi-lock/',vwl.member_wifi_lock,name='member_wifi_lock'),
    path('members/',vmem.members,name='members'), path('members/<int:pk>/',vmd.member_detail,name='member_detail'), path('presence/ping/',ppres.ping,name='page_presence_ping'), path('presence/leave/',ppres.leave,name='page_presence_leave'), path('members/<int:pk>/support/',vmd.member_support,name='member_support'), path('members/<int:pk>/password/',vmem.member_password,name='member_password'),
    path('vouchers/<int:pk>/live/',vinstant.voucher_live,name='voucher_live'),   # the live router badge (core/instant.py)
    path('members/<int:pk>/to-voucher/',vmconv.member_to_voucher,name='member_to_voucher'), path('members/converted/<int:pk>/restore/',vmconv.member_restore,name='member_restore'),
    path('members/<int:pk>/renew/',vmem.member_renew,name='member_renew'), path('members/<int:pk>/push/',vmem.member_push,name='member_push'), path('members/fix-routers/',vmem.member_fix_all,name='member_fix_all'),
    path('finance/agents/<int:pk>/statement/',va.agent_statement,name='agent_statement'),
    path('batches/<int:pk>/receipt/',va.batch_receipt,name='batch_receipt'),
    # Topology → Detail: TP-Link & other routers TapTap does not manage
    path('topology/routers/',vtopo.topology_routers,name='topology_routers'), path('topology/routers/find/',vtopo.topology_router_find,name='topology_router_find'),
    path('topology/routers/action/',vtopo.topology_router_action,name='topology_router_action'),
    path('topology/routers/probe/',vtopo.topology_router_probe,name='topology_router_probe'),
    # Security: Fix dialogs (plan time for router users, voucher sharing, default admin account)
    path('security/plan-limits/<int:pk>/',vsecfix.security_plan_limits,name='security_plan_limits'),
    path('security/sharing/',vsecfix.security_sharing,name='security_sharing'),
    path('security/admin-account/<int:pk>/',vsecfix.security_admin_account,name='security_admin_account'),
    path('plans/fix-profile/',views.plan_fix_profile,name='plan_fix_profile'),
    path('batches/<int:pk>/health/',vdetail.batch_health_action,name='batch_health_action'),
    path('security/protection/<int:pk>/',vsecfix.security_protection,name='security_protection'),
    # Field mapping: put routers on a real map (core/geomap.py)
    path('topology/field/',vgeo.topology_field,name='topology_field'),
    path('topology/field/save/',vgeo.topology_field_save,name='topology_field_save'),
    path('topology/geo/',vgeo.topology_geo,name='topology_geo'),
    path('topology/labels/',vgeo.topology_labels,name='topology_labels'),
    path('routers/<int:pk>/ports/blink/',views_ports.port_blink,name='port_blink'),
    path('routers/<int:pk>/clock/',vclock.clock_status,name='router_clock'), path('routers/<int:pk>/clock/read/',vclock.clock_read,name='router_clock_read'), path('routers/<int:pk>/clock/set/',vclock.clock_set,name='router_clock_set'),
    # Connection lab, internet-line switch, DHCP lease, Traffic → Idle / Slow / Lines (core/views_flow.py)
    path('flow/lab/',vflow.flow_lab,name='flow_lab'), path('flow/lab/run/',vflow.flow_lab_run,name='flow_lab_run'),
    path('flow/lab/verdict/',vflow.flow_lab_verdict,name='flow_lab_verdict'), path('flow/live/',vflow.flow_live,name='flow_live'),
    path('flow/test/<int:pk>/',vflow.flow_test,name='flow_test'), path('flow/line/',vflow.flow_line,name='flow_line'),
    path('flow/lines/',vflow.flow_lines,name='flow_lines'), path('flow/idle/',vflow.flow_idle,name='flow_idle'),
    path('flow/slow/',vflow.flow_slow,name='flow_slow'), path('flow/slow/scan/',vflow.flow_slow_scan,name='flow_slow_scan'),
    path('flow/dhcp/',vflow.flow_dhcp,name='flow_dhcp'),
    path('flow/speed/',vflow.flow_speed,name='flow_speed'), path('flow/speed/check/',vflow.flow_speed_check,name='flow_speed_check'),
    path('flow/speed/fix/',vflow.flow_speed_fix,name='flow_speed_fix'), path('flow/speed/lane/',vflow.flow_speed_lane,name='flow_speed_lane'),
    path('network-tools/',vnt.network_tools,name='network_tools'), path('network-tools/run/',vnt.network_tools_run,name='network_tools_run'),
    path('network-tools/test/<int:pk>/',vnt.network_tools_test,name='network_tools_test'),
    path('network-tools/path/',vnt.network_tools_path,name='network_tools_path'), path('network-tools/devices/',vnt.network_tools_devices,name='network_tools_devices'),
    path('network-tools/verdict/',vnt.network_tools_verdict,name='network_tools_verdict'), path('network-tools/save-chain/',vnt.network_tools_save_chain,name='network_tools_save_chain'),
    path('network-tools/blob/',vnt.network_tools_blob,name='network_tools_blob'), path('network-tools/sink/',vnt.network_tools_sink,name='network_tools_sink'),
    # Fit — the AI technician (core/fit_ai.py). The views check business, person and permission themselves.
    path('fit/state/',vfit.fit_state,name='fit_state'), path('fit/ask/',vfit.fit_ask,name='fit_ask'),
    path('fit/action/<int:pk>/',vfit.fit_action,name='fit_action'), path('fit/settings/',vfit.fit_settings,name='fit_settings'), path('fit/look/',vfit.fit_look,name='fit_look'), path('fit/tours/',vfit.fit_tours,name='fit_tours'),
    path('fit/new/',vfit.fit_new,name='fit_new'), path('fit/dashboards/',vfit.fit_dashboards_page,name='fit_dashboards_page'), path('fit/dashboards/<int:pk>/',vfit.fit_dashboard,name='fit_dashboard'), path('fit/dashboards/<int:pk>/data/',vfit.fit_dashboard_data,name='fit_dashboard_data'), path('fit/chart/',vfit.fit_chart_data,name='fit_chart_data'),
    path('fit/monitors/',vfit.fit_monitors_page,name='fit_monitors_page'), path('fit/monitors/<int:pk>/',vfit.fit_monitor_toggle,name='fit_monitor_toggle'),
    path('fit/missions/',vfit.fit_missions_page,name='fit_missions_page'), path('fit/missions/data/',vfit.fit_missions_data,name='fit_missions_data'), path('fit/missions/<int:pk>/',vfit.fit_mission_op,name='fit_mission_op'),
    path('fit/workspace/',vfit.fit_workspace,name='fit_workspace'), path('fit/workspace/data/',vfit.fit_workspace_data,name='fit_workspace_data'), path('fit/tables/<int:pk>/',vfit.fit_table,name='fit_table'), path('fit/tables/<int:pk>/data/',vfit.fit_table_data,name='fit_table_data'),
    # change plan: a whole batch or one voucher (core/plan_swap.py)
    path('batches/<int:pk>/plan/', vps.batch_plan_change, name='batch_plan_change'), path('batches/<int:pk>/plan/preview/', vps.batch_plan_preview, name='batch_plan_preview'),
    path('vouchers/<int:pk>/plan/', vps.voucher_plan_change, name='voucher_plan_change'), path('vouchers/<int:pk>/plan/preview/', vps.voucher_plan_preview, name='voucher_plan_preview'),
    path('plan-changes/<int:pk>/undo/', vps.plan_swap_undo, name='plan_swap_undo'),
]

import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_callkit_incoming/entities/entities.dart';
import 'package:flutter_callkit_incoming/flutter_callkit_incoming.dart';
import 'package:uuid/uuid.dart';

import '../app/health.dart';
import '../push/push.dart';

/// Keeps a call going while TapTap is not on the screen (Android).
///
/// Without it, Android silences the microphone as soon as you switch to another app during a call (the other side
/// hears nothing), and may stop TapTap a little later — which looks like a crash. With it, the phone shows an
/// "ongoing call" notification with a Hang up button, backed by a foreground service of type phone call +
/// microphone (flutter_callkit_incoming's own service, the same one that runs for a call answered on the phone's
/// call screen).
///
///   * outgoing calls, and calls answered inside the app: started here ([begin])
///   * a call answered on the phone's call screen: that service already runs — nothing to start
///   * a call that was ALSO ringing on the phone's call screen when it was answered inside the app: that ringing is
///     stopped first, without telling TapTap "declined" ([silenced])
///
/// Nothing here may break a call: every step is optional and only logged when it fails.
class CallService {
  CallService._();

  static const _native = MethodChannel('taptap/notifications');     // android/…/MainActivity.kt
  static String? _id;                      // the phone's id for the call that is on
  static String? _cid;                     // TapTap's id for it, when known
  static bool _ours = false;               // started here (not by the phone's call screen)
  static bool _connected = false;
  static final Set<String> _silenced = {}; // rings stopped here because the call was answered in the app
  static void Function()? _hangup;
  static int _gen = 0;                     // [end] while [begin] was still starting: begin undoes its own start

  /// TapTap's id of the call that is on (null when none).
  static String? get activeCid => _cid;

  /// Was this ringing (phone's call screen) stopped by the app itself? Then its "declined" event is not a decline.
  static bool silenced(String uuid) => _silenced.contains(uuid);

  /// The call screen opened.
  static Future<void> begin({required String? callId, required String name, required bool video, required bool incoming,
      required void Function() onHangup}) async {
    final gen = ++_gen;
    _hangup = onHangup;
    _cid = callId;
    _connected = false;
    if (!Platform.isAndroid) return;
    try {
      if (incoming && callId != null) {
        final ring = Push.uuidFor(callId);
        final calls = await FlutterCallkitIncoming.activeCalls();
        if (gen != _gen) return;            // the call already ended
        final same = calls.where((c) => c.id == ring).toList();
        if (same.isNotEmpty && same.first.isAccepted) {
          _id = ring;                       // answered on the phone's call screen: its service is already running
          _ours = false;
          Health.crumb('service: phone call screen');
          return;
        }
        if (same.isNotEmpty) {
          _silenced.add(ring);              // it was ringing there too: stop that (not a "decline")
          await FlutterCallkitIncoming.endCall(ring);
        }
      }
      if (gen != _gen) return;
      final id = const Uuid().v4();
      _id = id;
      _ours = true;
      await FlutterCallkitIncoming.startCall(CallKitParams(
        id: id,
        nameCaller: name,
        appName: 'TapTap',
        handle: video ? 'TapTap video call' : 'TapTap call',
        type: video ? 1 : 0,
        callingNotification: const NotificationParams(showNotification: true, isShowCallback: false, subtitle: 'TapTap call'),
        extra: <String, dynamic>{'cid': callId ?? '', 'mine': true},
        // the plain notification (title, text, Hang up): the custom "call style" one needs extra care on Android 14
        android: const AndroidParams(isCustomNotification: false, isShowCallID: true),
      ));
      if (gen != _gen) {                    // the call ended while the phone was starting this: stop it again
        await FlutterCallkitIncoming.endCall(id);
        Timer(const Duration(seconds: 2), () => FlutterCallkitIncoming.endCall(id).catchError((_) {}));
        return;
      }
      Health.crumb('service: started');
    } catch (e) {
      Health.crumb('service: not started ($e)');
    }
  }

  /// The call connected: the notification says so (only for the one started here).
  static Future<void> connected({String? callId}) async {
    if (callId != null) _cid = callId;
    final id = _id;
    if (id == null || !_ours || _connected || !Platform.isAndroid) return;
    _connected = true;
    try {
      await FlutterCallkitIncoming.setCallConnected(id);
    } catch (_) {}
  }

  /// TapTap gave the outgoing call its id.
  static void know(String callId) {
    if (_hangup != null) _cid = callId;
  }

  /// The call ended in the app: stop the service and the notification.
  static Future<void> end() async {
    _gen++;
    final id = _id;
    _id = null;
    _cid = null;
    _hangup = null;
    _ours = false;
    _connected = false;
    if (id == null || !Platform.isAndroid) return;
    try {
      await FlutterCallkitIncoming.endCall(id);
    } catch (_) {}
    // A very short call can end before the phone has even registered it: ask once more a moment later
    // (ending a call the phone no longer has does nothing).
    Timer(const Duration(seconds: 2), () => FlutterCallkitIncoming.endCall(id).catchError((_) {}));
    Timer(const Duration(minutes: 2), _silenced.clear);
  }

  /// "Hang up" pressed on the ongoing-call notification (or the phone ended the call): end it in the app.
  /// True when it was the call that is on.
  static bool hangupFromPhone(String uuid) {
    if (uuid.isEmpty || uuid != _id) return false;
    final h = _hangup;
    Health.crumb('service: hang up from the notification');
    if (h != null) h();
    return true;
  }

  /// Android 12+: a Bluetooth headset can only carry the call when TapTap may use "Nearby devices". Asked once,
  /// before a call, and only when such a headset is connected right now. Never blocks a call for long.
  static Future<void> askBluetoothIfNeeded() async {
    if (!Platform.isAndroid) return;
    try {
      await _native.invokeMethod<bool>('nearbyForCalls').timeout(const Duration(seconds: 25));
    } catch (_) {}
  }
}

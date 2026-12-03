import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_callkit_incoming/flutter_callkit_incoming.dart';

import '../app/health.dart';
import '../push/push.dart';

/// Keeps a call going while TapTap is not on the screen (Android).
///
/// Without it, Android silences the microphone as soon as you switch to another app during a call (the other side
/// hears nothing), and may stop TapTap a little later — which looks like a crash. With it, the phone shows a
/// "call in progress" notification with a Hang up button, backed by a foreground service of type microphone (+ camera
/// on video).
///
///   * outgoing calls, and calls answered inside the app: TapTap's OWN service (TapTapCallService in
///     android/…/MainActivity.kt, written by tool/configure_platforms.py), started only once the microphone is on
///     ([keep]). It is started with a plain start and makes itself a foreground service at once; start and stop reach
///     it in order — so a call that ends at once (no microphone, the caller already gone) can never stop it before it
///     became a foreground service. That race closed the app on Android 8–14 ("did not then call startForeground") when
///     these calls went through the phone-call plugin's service, which also registered each of them as a phone call
///     with Android's Telecom (taking over the call audio next to the call's own).
///   * a call answered on the phone's call screen: the phone-call plugin's own service already runs — nothing to
///     start; it is stopped only once it has had time to start ([_whenSafe])
///   * a call that was ALSO ringing on the phone's call screen when it was answered inside the app: that ringing is
///     stopped first, without telling TapTap "declined" ([silenced])
///
/// Nothing here may break a call: every step is optional and only logged when it fails.
class CallService {
  CallService._();

  static const _native = MethodChannel('taptap/notifications');     // android/…/MainActivity.kt
  static const _events = MethodChannel('taptap/call');              // MainActivity → app: "Hang up" on the notification
  static String? _ring;                    // the phone's id of a call answered on its call screen (its service runs)
  static String? _cid;                     // TapTap's id for the call that is on, when known
  static bool _kept = false;               // TapTap's own call service was started for this call
  static String _name = '';
  static bool _video = false;
  static final Set<String> _silenced = {}; // rings stopped here because the call was answered in the app
  static void Function()? _hangup;
  static int _gen = 0;                     // [end] while [begin] was still starting: begin undoes its own start
  static bool _listening = false;
  static Future<void>? _beginning;         // [keep] waits for it: was this call answered on the phone's call screen?
  /// When the phone-call plugin last started its own foreground service (an answer on its call screen).
  static DateTime _pluginServiceAt = DateTime.fromMillisecondsSinceEpoch(0);
  static const _pluginServiceGrace = Duration(seconds: 6);

  /// TapTap's id of the call that is on (null when none).
  static String? get activeCid => _cid;

  /// Was this ringing (phone's call screen) stopped by the app itself? Then its "declined" event is not a decline.
  static bool silenced(String uuid) => _silenced.contains(uuid);

  /// The phone's call screen answered a call: the plugin is starting its foreground service right now.
  static void answeredOnPhone() => _pluginServiceAt = DateTime.now();

  /// The call screen opened.
  static Future<void> begin({required String? callId, required String name, required bool video, required bool incoming,
      required void Function() onHangup}) {
    final f = _begin(callId: callId, name: name, video: video, incoming: incoming, onHangup: onHangup);
    _beginning = f;
    return f;
  }

  static Future<void> _begin({required String? callId, required String name, required bool video, required bool incoming,
      required void Function() onHangup}) async {
    final gen = ++_gen;
    _hangup = onHangup;
    _cid = callId;
    _name = name;
    _video = video;
    _kept = false;
    _ring = null;
    if (!Platform.isAndroid) return;
    _listen();
    if (!incoming || callId == null) return;
    try {
      final ring = Push.uuidFor(callId);
      final calls = await FlutterCallkitIncoming.activeCalls();
      if (gen != _gen) return;              // the call already ended
      final same = calls.where((c) => c.id == ring).toList();
      if (same.isNotEmpty && same.first.isAccepted) {
        _ring = ring;                       // answered on the phone's call screen: its service is already running
        answeredOnPhone();
        Health.crumb('service: phone call screen');
        return;
      }
      if (same.isNotEmpty) {
        _silenced.add(ring);                // it was ringing there too: stop that (not a "decline")
        await FlutterCallkitIncoming.endCall(ring);
      }
    } catch (e) {
      Health.crumb('service: ring check failed ($e)');
    }
  }

  /// The microphone is on: from now on the call keeps running when TapTap leaves the screen. Again with
  /// [video] when the camera comes on (the service then also keeps the camera).
  static Future<void> keep({String? name, bool? video}) async {
    try {
      await _beginning;                     // first know whether the phone's call screen answered it (its service runs)
    } catch (_) {}
    if (!Platform.isAndroid || _hangup == null || _ring != null) return;   // no call, or the plugin's service runs
    if (name != null && name.isNotEmpty) _name = name;
    if (video == true) _video = true;
    final gen = _gen;
    try {
      final ok = await _native.invokeMethod<bool>('callKeep', {'on': true, 'name': _name, 'video': _video});
      if (gen != _gen) {                    // the call ended while this was starting: stop it again
        await _native.invokeMethod<bool>('callKeep', {'on': false});
        return;
      }
      _kept = ok == true;
      Health.crumb(_kept ? 'service: on' : 'service: not started');
    } catch (e) {
      Health.crumb('service: not started ($e)');
    }
  }

  /// The call connected (kept for the call screen; the notification already counts the time).
  static Future<void> connected({String? callId}) async {
    if (callId != null) _cid = callId;
  }

  /// TapTap gave the outgoing call its id.
  static void know(String callId) {
    if (_hangup != null) _cid = callId;
  }

  /// The call ended in the app: stop the service and the notification.
  static Future<void> end() async {
    _gen++;
    final ring = _ring, kept = _kept;
    _ring = null;
    _cid = null;
    _hangup = null;
    _kept = false;
    if (!Platform.isAndroid) return;
    if (kept) {
      try {
        await _native.invokeMethod<bool>('callKeep', {'on': false});
      } catch (_) {}
    }
    if (ring != null) _whenSafe(() => FlutterCallkitIncoming.endCall(ring));
    Timer(const Duration(minutes: 2), _silenced.clear);
  }

  /// Clear what the phone's call screen may still show (after every call screen closed).
  static void tidy() {
    if (!Platform.isAndroid) {
      FlutterCallkitIncoming.endAllCalls().catchError((_) {});
      return;
    }
    _whenSafe(FlutterCallkitIncoming.endAllCalls);
  }

  /// Stopping the plugin's service (endCall / endAllCalls) before it became a foreground service closes the app:
  /// right after an answer on the phone's call screen, wait until it has certainly started.
  static void _whenSafe(Future<dynamic> Function() stop) {
    final wait = _pluginServiceGrace - DateTime.now().difference(_pluginServiceAt);
    Future<void> run() async {
      try {
        await stop();
      } catch (_) {}
    }
    if (wait > Duration.zero) {
      Timer(wait, run);
    } else {
      run();
    }
  }

  /// "Hang up" pressed on the plugin's ongoing-call notification (or the phone ended the call): end it in the app.
  /// True when it was the call that is on.
  static bool hangupFromPhone(String uuid) {
    if (uuid.isEmpty || uuid != _ring) return false;
    final h = _hangup;
    Health.crumb('service: hang up from the phone');
    if (h != null) h();
    return true;
  }

  /// "Hang up" on TapTap's own call-in-progress notification.
  static void _listen() {
    if (_listening) return;
    _listening = true;
    _events.setMethodCallHandler((call) async {
      if (call.method == 'hangup') {
        final h = _hangup;
        Health.crumb('service: hang up from the notification');
        if (h != null) h();
      }
      return null;
    });
  }

  /// Android 12+: a Bluetooth headset can only carry the call when TapTap may use "Nearby devices". Asked once,
  /// before a call, and only when such a headset is connected right now. Never blocks a call for long.
  static Future<void> askBluetoothIfNeeded() async {
    if (!Platform.isAndroid) return;
    try {
      await _native.invokeMethod<bool>('nearbyForCalls').timeout(const Duration(seconds: 25));
    } catch (_) {}
  }

  /// The screen goes dark while the phone is held at the ear (a cheek can no longer press Hang up), and lights up
  /// again when it is taken away. Only for a voice call on the earpiece.
  static bool _ear = false;
  static Future<void> atEar(bool on) async {
    if (!Platform.isAndroid || on == _ear) return;
    _ear = on;
    try {
      await _native.invokeMethod<bool>('atEar', {'on': on});
    } catch (_) {}
  }
}

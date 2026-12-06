import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite/sqflite.dart' show getDatabasesPath;

import 'api.dart';
import 'version.dart';

/// How the app is doing on this phone — reported to TapTap (POST /api/mobile/v1/reports/ → Platform › Server › Phone
/// app), so a crash during a call can be found and fixed instead of guessed at.
///
///   * a short trail of the last steps (calls, screens, errors) — [crumb]
///   * a marker on disk while a call is on: if the app stops without ending the call, the next start reports
///     "closed during a call" with the call's last steps — [callStarted] / [callStep] / [callEnded]
///   * after every call, how it went: length, round trip, lost audio, relay or direct, why it ended
///   * Dart errors the app survived (FlutterError.onError / PlatformDispatcher.onError), each kind once per run
///   * Android: a Java/Kotlin crash's stack trace (kept by MainActivity) and Android's own record of why the app
///     last stopped — a native crash (e.g. in WebRTC), a freeze, or being closed for memory
///
/// Reports wait on the phone (a small file) until TapTap answers; nothing here may ever break the app itself.
class Health {
  Health._();

  static const _native = MethodChannel('taptap/notifications');     // android/…/MainActivity.kt
  static const _maxTrail = 60;
  static const _maxQueue = 40;
  static final List<Map<String, dynamic>> _trail = [];
  static final List<Map<String, dynamic>> _queue = [];
  static final Set<String> _seenErrors = {};
  static Directory? _dir;
  static Map<String, dynamic> _device = {};
  static Map<String, dynamic>? _call;                                // the call that is on, as kept on disk
  static Timer? _flushTimer, _writeTimer;
  static bool _flushing = false;
  static final _rnd = Random();

  static String get os => '${_device['os'] ?? Platform.operatingSystem}';
  static String get deviceName => '${_device['name'] ?? ''}';

  /// Once, before runApp: error hooks, then what the last run left behind.
  static Future<void> init() async {
    final flutterError = FlutterError.onError;
    FlutterError.onError = (details) {
      flutterError?.call(details);
      error(details.exception, details.stack, where: details.library ?? 'flutter');
    };
    PlatformDispatcher.instance.onError = (e, st) {
      debugPrint('Uncaught: $e');
      error(e, st, where: 'async');
      return true;                                   // handled: never take the app down for a report
    };
    try {
      final base = await getDatabasesPath();
      final d = Directory(p.join(base, 'taptap_health'));
      if (!await d.exists()) await d.create(recursive: true);
      _dir = d;
      await _loadQueue();
      await _readDevice();
      await _lastRun();
    } catch (e) {
      debugPrint('Health: $e');
    }
  }

  // ───────── trail ─────────
  /// One step worth remembering (no names or message text — only what the app was doing).
  static void crumb(String m) {
    _trail.add({'t': DateTime.now().millisecondsSinceEpoch, 'm': m.length > 160 ? m.substring(0, 160) : m});
    if (_trail.length > _maxTrail) _trail.removeRange(0, _trail.length - _maxTrail);
    if (_call != null) _saveCallSoon();
  }

  static List<Map<String, dynamic>> get trail => List.unmodifiable(_trail);

  // ───────── calls ─────────
  /// A call screen opened: from now until [callEnded], a stop of the app is "closed during a call".
  static void callStarted({required String kind, required bool video}) {
    _call = {'open': true, 'started': DateTime.now().millisecondsSinceEpoch, 'kind': kind, 'video': video, 'app': appVersion};
    crumb('call: open ($kind${video ? ', video' : ''})');
    _saveCallNow();
  }

  /// A step of the call (phase, reconnect, path…) — kept with the marker, so a crash shows where it was.
  static void callStep(String m, [Map<String, dynamic>? stats]) {
    if (_call == null) return;
    if (stats != null) _call!['stats'] = stats;
    crumb('call: $m');
  }

  /// The call is over, cleanly: no "closed during a call" next time; one "call" report with how it went.
  static void callEnded(Map<String, dynamic> summary) {
    final c = _call;
    _call = null;
    _writeTimer?.cancel();
    unawaited(_dropCallFile());
    if (c == null) return;
    crumb('call: ended (${summary['end']})');
    _add({
      'kind': 'call',
      'title': '${c['video'] == true ? 'Video' : 'Voice'} call · ${summary['end']}',
      'data': {...summary, 'kind': c['kind']},
    });
  }

  static Future<File?> _callFile() async => _dir == null ? null : File(p.join(_dir!.path, 'call.json'));

  static Future<void> _dropCallFile() async {
    try {
      final f = await _callFile();
      if (f != null && await f.exists()) await f.delete();
    } catch (_) {}
  }

  static void _saveCallSoon() {
    if (_writeTimer?.isActive == true) return;
    _writeTimer = Timer(const Duration(milliseconds: 400), _saveCallNow);
  }

  static void _saveCallNow() {
    final c = _call;
    if (c == null) return;
    final f = _dir == null ? null : File(p.join(_dir!.path, 'call.json'));
    if (f == null) return;
    try {
      final keep = {...c, 'trail': _trail.length > 30 ? _trail.sublist(_trail.length - 30) : List.of(_trail)};
      f.writeAsStringSync(jsonEncode(keep), flush: true);          // small: written whole, at once
    } catch (_) {}
  }

  // ───────── errors ─────────
  /// A Dart error the app survived: reported once per kind per run, at most 12 per run.
  static void error(Object e, StackTrace? st, {String where = ''}) {
    final text = '$e';
    final key = text.length > 120 ? text.substring(0, 120) : text;
    crumb('error: ${key.split('\n').first}');
    if (_seenErrors.length >= 12 || !_seenErrors.add(key)) return;
    _add({
      'kind': 'error',
      'title': '${e.runtimeType}: ${text.split('\n').first}',
      'detail': '${st ?? ''}',
      'data': {'where': where, 'trail': trail},
    });
  }

  // ───────── what the last run left behind ─────────
  static Future<void> _readDevice() async {
    if (!Platform.isAndroid) {
      _device = {'os': '${Platform.operatingSystem} ${Platform.operatingSystemVersion}'.trim(), 'name': Platform.isIOS ? 'iPhone' : ''};
      return;
    }
    try {
      final d = await _native.invokeMapMethod<String, dynamic>('deviceInfo');
      if (d != null) {
        _device = {
          'os': 'Android ${d['release'] ?? '?'} (SDK ${d['sdk'] ?? '?'})',
          'name': '${d['maker'] ?? ''} ${d['model'] ?? ''}'.trim(),
        };
      }
    } catch (_) {
      _device = {'os': 'Android'};
    }
  }

  static Future<void> _lastRun() async {
    // 1 · a call that never ended
    Map<String, dynamic>? lost;
    try {
      final f = await _callFile();
      if (f != null && await f.exists()) {
        final d = jsonDecode(await f.readAsString());
        if (d is Map && d['open'] == true) lost = d.cast<String, dynamic>();
        await f.delete();
      }
    } catch (_) {}
    // 2 · Android: the Java/Kotlin crash MainActivity kept, and Android's own records since last time
    Map<String, dynamic>? javaCrash;
    List<Map<String, dynamic>> exits = const [];
    if (Platform.isAndroid) {
      try {
        final c = await _native.invokeMapMethod<String, dynamic>('lastCrash');
        if (c != null && '${c['trace'] ?? ''}'.isNotEmpty) javaCrash = c;
      } catch (_) {}
      try {
        final since = await _readInt('exits_since');
        final r = await _native.invokeListMethod<dynamic>('exitReasons', {'since': since});
        exits = (r ?? const []).whereType<Map>().map((e) => e.cast<String, dynamic>()).toList();
        final newest = exits.fold<int>(since, (m, e) => max(m, (e['time'] as num?)?.toInt() ?? 0));
        await _writeInt('exits_since', newest);
        if (since == 0) exits = const [];                           // first run of this version: only learn where "now" is
      } catch (_) {}
    }
    final callStart = (lost?['started'] as num?)?.toInt();
    bool duringCall(int t) => callStart != null && t >= callStart - 1000;

    if (javaCrash != null) {
      final t = (javaCrash['time'] as num?)?.toInt() ?? DateTime.now().millisecondsSinceEpoch;
      final trace = '${javaCrash['trace']}';
      _add({
        'kind': 'crash',
        'at': t,
        'title': trace.split('\n').firstWhere((l) => l.trim().isNotEmpty, orElse: () => 'Crash').trim(),
        'detail': trace,
        'data': {'thread': javaCrash['thread'], if (duringCall(t)) 'call': _callBits(lost), if (duringCall(t)) 'trail': lost?['trail']},
      });
    }
    for (final e in exits) {
      final reason = toReason((e['reason'] as num?)?.toInt() ?? 0);
      final t = (e['time'] as num?)?.toInt() ?? 0;
      final kind = switch (reason) {
        'crash native' => 'native',
        'anr' => 'anr',
        'crash' => javaCrash == null ? 'crash' : '',             // already reported with its stack trace
        // during a call, every other way the app stopped is reported too — nothing is left unexplained
        'low memory' || 'excessive resources' || 'freezer' || 'signaled' || 'exit self' || 'dependency died' || 'other' ||
        'unknown' || 'permission change' || 'initialization failure' =>
          duringCall(t) ? 'killed' : '',
        'user requested' || 'user stopped' => duringCall(t) ? 'killed' : '',      // titled apart below
        _ => '',
      };
      if (kind.isEmpty) continue;
      final desc = '${e['description'] ?? ''}'.trim();
      final where = kind == 'native' ? nativeWhere('${e['trace'] ?? ''}') : '';
      final cause = kind == 'native' ? nativeCause('${e['trace'] ?? ''}') : '';
      _add({
        'kind': kind,
        'at': t,
        'title': switch (kind) {
          'native' => 'Native crash${(e['status'] ?? 0) != 0 ? ' (signal ${e['status']})' : ''}'
              '${where.isEmpty ? '' : ' in $where'}${cause.isNotEmpty ? ': $cause' : desc.isEmpty ? '' : ': $desc'}',
          'anr' => 'App not responding${desc.isEmpty ? '' : ': $desc'}',
          'killed' => reason.startsWith('user')
              ? 'Closed from the phone during a call ($reason — swiped away or Force stop)'
              : 'Closed by Android during a call: $reason${desc.isEmpty ? '' : ' ($desc)'}',
          _ => 'Crash${desc.isEmpty ? '' : ': $desc'}',
        },
        'detail': '${e['trace'] ?? ''}',
        'data': {
          'exit': reason, 'status': e['status'], 'importance': e['importance'], 'pss_kb': e['pss'], 'rss_kb': e['rss'],
          if (duringCall(t)) 'call': _callBits(lost),
          if (duringCall(t)) 'trail': lost?['trail'],
        },
      });
      if (duringCall(t)) lost = null;                               // explained: no separate "closed during a call"
    }
    if (lost != null) {
      _add({
        'kind': 'call_lost',
        'at': callStart,
        'title': 'The app stopped during a ${lost['video'] == true ? 'video' : 'voice'} call',
        'data': {'call': _callBits(lost), 'trail': lost['trail'], 'app_then': lost['app']},
      });
    }
    if (_queue.isNotEmpty) await _saveQueue();
  }

  static Map<String, dynamic> _callBits(Map<String, dynamic>? c) => {
        if (c != null) 'kind': c['kind'],
        if (c != null) 'video': c['video'],
        if (c?['stats'] is Map) ...(c!['stats'] as Map).cast<String, dynamic>(),
      };

  /// The library a native crash happened in, from its tombstone's readable strings (Android 12+): the first app or
  /// plugin library on the crashing thread — not the C library or Android's runtime, which only pass the crash on.
  @visibleForTesting
  static String nativeWhere(String trace) {
    const plumbing = {'libc.so', 'libart.so', 'libbase.so', 'liblog.so', 'libutils.so', 'libc++.so', 'libdl.so', 'libm.so'};
    for (final m in RegExp(r'lib[\w\-.+]*\.so').allMatches(trace)) {
      final lib = m.group(0)!;
      if (!plumbing.contains(lib)) return lib;
    }
    return '';
  }

  /// The Java error behind a native abort, when the tombstone kept it in the app's log (MainActivity puts those lines
  /// first, under "-- the error behind it (app log) --"): e.g. "IllegalStateException: RtpReceiver has been disposed."
  /// WebRTC's "jvm.cc line 81" abort is only the messenger of such an error. '' when there is none.
  @visibleForTesting
  static String nativeCause(String trace) {
    const mark = '-- the error behind it (app log) --';
    if (!trace.startsWith(mark)) return '';
    final end = trace.indexOf('-- the crash --');
    final part = trace.substring(mark.length, end < 0 ? trace.length : end);
    final rx = RegExp(r'(?:^|[\s.$])([A-Z]\w*(?:Exception|Error))(:.*)?$');
    for (final raw in part.split('\n')) {
      final l = raw.trim();
      if (l.isEmpty || l.startsWith('at ')) continue;
      final m = rx.firstMatch(l);
      if (m == null) continue;
      final text = '${m.group(1)}${m.group(2) ?? ''}'.trim();
      return text.length > 160 ? '${text.substring(0, 157)}…' : text;
    }
    return '';
  }

  /// ApplicationExitInfo.REASON_* in words.
  @visibleForTesting
  static String toReason(int r) => const {
        1: 'exit self', 2: 'signaled', 3: 'low memory', 4: 'crash', 5: 'crash native', 6: 'anr', 7: 'initialization failure',
        8: 'permission change', 9: 'excessive resources', 10: 'user requested', 11: 'user stopped', 12: 'dependency died',
        13: 'other', 14: 'freezer', 15: 'package state change', 16: 'package updated',
      }[r] ??
      'unknown';

  // ───────── the queue on disk ─────────
  static void _add(Map<String, dynamic> r) {
    _queue.add({
      'id': '${DateTime.now().microsecondsSinceEpoch.toRadixString(36)}-${_rnd.nextInt(1 << 30).toRadixString(36)}',
      'at': DateTime.now().millisecondsSinceEpoch,
      'app': appVersion,
      'os': os,
      'device': deviceName,
      'platform': Platform.isAndroid ? 'android' : (Platform.isIOS ? 'ios' : 'other'),
      ...r,
    });
    if (_queue.length > _maxQueue) _queue.removeRange(0, _queue.length - _maxQueue);
    unawaited(_saveQueue());
    _flushTimer?.cancel();
    _flushTimer = Timer(const Duration(seconds: 4), flush);
  }

  static File? get _queueFile => _dir == null ? null : File(p.join(_dir!.path, 'queue.json'));

  static Future<void> _loadQueue() async {
    try {
      final f = _queueFile;
      if (f == null || !await f.exists()) return;
      final d = jsonDecode(await f.readAsString());
      if (d is List) _queue.addAll(d.whereType<Map>().map((e) => e.cast<String, dynamic>()));
    } catch (_) {}
  }

  static Future<void> _saveQueue() async {
    try {
      final f = _queueFile;
      if (f == null) return;
      final tmp = File('${f.path}.tmp');
      await tmp.writeAsString(jsonEncode(_queue), flush: true);
      await tmp.rename(f.path);
    } catch (_) {}
  }

  static Future<int> _readInt(String name) async {
    try {
      final f = File(p.join(_dir!.path, name));
      return int.tryParse((await f.readAsString()).trim()) ?? 0;
    } catch (_) {
      return 0;
    }
  }

  static Future<void> _writeInt(String name, int v) async {
    try {
      await File(p.join(_dir!.path, name)).writeAsString('$v', flush: true);
    } catch (_) {}
  }

  /// Send what is waiting (signed in only). Called after sign-in / start, after a call, and a few seconds after a
  /// new report; failures simply wait for the next time.
  static Future<void> flush() async {
    if (_flushing || _queue.isEmpty || !Api.I.signedIn) return;
    _flushing = true;
    try {
      final batch = _queue.take(20).toList();
      await Api.I.post('/api/mobile/v1/reports/', {'app': appVersion, 'reports': batch}, const Duration(seconds: 20));
      final sent = batch.map((e) => e['id']).toSet();
      _queue.removeWhere((e) => sent.contains(e['id']));
      await _saveQueue();
      if (_queue.isNotEmpty) _flushTimer = Timer(const Duration(seconds: 2), flush);
    } catch (_) {
      // offline or TapTap busy: next time
    } finally {
      _flushing = false;
    }
  }
}

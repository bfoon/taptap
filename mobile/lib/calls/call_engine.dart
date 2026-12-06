import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_webrtc/flutter_webrtc.dart';
import 'package:wakelock_plus/wakelock_plus.dart';

import '../app/api.dart';
import '../app/health.dart';
import '../app/sounds.dart';
import 'call_service.dart';

enum CallPhase { starting, ringing, connecting, live, reconnecting, ended }

/// A TapTap call — the phone side of the website's call window (static/js/chat-call.js).
///
/// Same protocol, so the app can call the web, the web can call the app, and customers on the Wi-Fi page can ring
/// the app: three media slots in this order — audio, camera, screen — plus a pre-agreed data channel (id 0) for
/// small control messages (hello, mic/camera state, bye). The offer and answer travel through TapTap
/// (/chat/call/act/ + /chat/call/poll/); the voice itself goes phone ↔ phone, encrypted (DTLS-SRTP).
/// A dropped line reconnects with an ICE restart: the caller re-offers, the callee asks it to.
///
/// Slow lines (a weak Wi-Fi hop, 2G/3G, a busy hotspot) get extra patience everywhere:
///   * every signalling step (accept, offer, answer, hang-up) is tried again when the request times out, instead
///     of ending the call — only a real "no" from TapTap stops it
///   * the connection details wait for the TURN relay path (which works through any network) up to [gatherMaxMs]
///   * a first connection that is slow or fails is retried with an ICE restart for up to [connectGiveUpMs] before
///     the call is given up — it used to hang up the moment the first attempt failed
///   * a switch between Wi-Fi and mobile data is noticed by the phone's own addresses changing ([_watchNetwork]) and
///     answered with an ICE restart at once, before the old path times out
///
/// Built so a call can never take the app down:
///   * every step after an `await` checks the call is still on; anything created after it ended is closed again
///   * on hang-up the video views let go of their streams FIRST, then tracks stop, then the data channel and the
///     connection close and are disposed (a renderer drawing from a track being torn down crashes in native code);
///     the views themselves are disposed only after all of that ([dispose]). A statistics read still under way is
///     waited for, and the connection is given a moment between closing and being disposed, so nothing WebRTC still
///     has queued on its own threads meets an object that is already gone
///   * the connection is never asked for its transceivers while it may still be announcing tracks: on Android that
///     list is rebuilt (and the old one thrown away) by the plugin on WebRTC's signalling thread at the same moment,
///     and the two collided — an error on that thread aborts the whole app (1.13.0, "jvm.cc line 81"). A track that
///     arrives is placed by the receiver it came on ([_slotOf])
///   * the steps of the call go to lib/app/health.dart: if the app stops mid-call, the next start reports where
///   * the call-in-progress service starts only once the microphone is on, and the screen goes dark while a voice call
///     is held at the ear — a cheek can no longer press Hang up ([_earCheck], lib/calls/call_service.dart)
///   * while live, the line is measured every 2 s ([quality]: round trip, lost audio, relay or direct) — shown as
///     signal bars on the call screen and sent with the call's report at the end
class CallEngine extends ChangeNotifier {
  CallEngine.outgoing({required this.thread, required this.title, this.video = false, this.customer = 0}) : callId = null, caller = true {
    peerName = title;
  }
  CallEngine.incoming({required String id, required String from, this.video = false})
      : callId = id,
        caller = false,
        thread = 0,
        customer = 0,
        title = from {
    peerName = from;
  }

  static const gatherMs = 4000;          // no TURN relay configured: wait this long for the network paths
  static const gatherMaxMs = 10000;      // with a relay: up to this long for its path on a slow line
  static const connectRescueMs = 12000;  // answered but not connected after this: try another path (ICE restart)
  static const connectGiveUpMs = 55000;  // … and give up only after this
  static const giveUpMs = 60000;

  final bool caller;
  final int thread;

  /// Calling a Wi-Fi customer back on their page (their record id), instead of a chat conversation.
  final int customer;

  /// The Wi-Fi customer on this call: voucher, time left, MAC address (from TapTap, staff side only).
  Map<String, dynamic>? customerCard;
  final String title;
  String? callId;
  bool video;

  CallPhase phase = CallPhase.starting;
  String status = 'Starting…';
  String reason = '';
  String peerName = '';
  String peerInitials = '';
  DateTime? liveAt;
  bool micOn = true;
  bool speakerOn = false;
  bool camOn = false;
  bool frontCam = true;
  bool remoteCam = false;
  bool remoteScreen = false;
  String? error;

  final remoteCamView = RTCVideoRenderer();
  final remoteScreenView = RTCVideoRenderer();
  final localView = RTCVideoRenderer();
  bool _views = false;                   // the three video views are ready (a voice call works without them)
  bool _viewsGone = false;               // … and disposed (only after the call let go of every stream)
  bool _disposed = false;

  /// The line right now: 0 unknown · 1 poor · 2 fair · 3 good (signal bars on the call screen).
  int quality = 0;
  String qualityText = '';
  bool relayed = false;                  // through the TURN relay (works anywhere; a little slower)
  int reconnects = 0;

  RTCPeerConnection? _pc;
  RTCDataChannel? _dc;
  MediaStream? _micStream, _camStream, _remoteCam, _remoteScreen;
  RTCRtpTransceiver? _tAudio, _tCam, _tScreen;
  Map<String, dynamic> _ice = {};
  Timer? _poll, _lost, _retry, _clock, _connectWatch, _statsTimer, _netTimer;
  Future<void>? _statsRun;               // a statistics read in flight: one at a time, and waited for at hang-up
  final _early = <RTCTrackEvent>[];      // the callee's video tracks that came before its transceivers were known
  int _streamSeq = 0;
  // measured while live (the call's report at the end)
  double _rttSum = 0;
  int _rttN = 0, _lostPk = 0, _recvPk = 0, _lostAt = -1, _recvAt = -1;
  String _netSig = '';
  bool _netWatch = true;
  DateTime? _answeredAt;                 // offer and answer exchanged: from here the line itself must connect
  int _relayCands = 0;                  // relay (TURN) paths found in this round of gathering
  bool _ended = false;
  int _rgen = 0, _rgenApplied = 0, _rgenSeen = 0, _raskSeen = 0;
  DateTime? _restarting, _askAt;

  Duration get elapsed => liveAt == null ? Duration.zero : DateTime.now().difference(liveAt!);

  // ───────── start ─────────
  Future<void> start({required String myName, required String myInitials}) async {
    _me = {'name': myName, 'initials': myInitials};
    Health.callStarted(kind: caller ? (customer > 0 ? 'call back a customer' : 'outgoing') : 'incoming', video: video);
    unawaited(CallService.begin(callId: callId, name: peerName, video: video, incoming: !caller, onHangup: hangup));
    try {
      await Future.wait([remoteCamView.initialize(), remoteScreenView.initialize(), localView.initialize()]);
      _views = true;
    } catch (e) {
      Health.callStep('video views unavailable ($e)');       // a voice call still works
    }
    if (_ended || _disposed) return;
    WakelockPlus.enable().catchError((_) {});
    try {
      await _getMic();
      if (_ended) return _release();
      Health.callStep('microphone on');
      unawaited(CallService.keep(name: peerName, video: video));   // the call keeps running off screen from here
      if (caller) {
        await _startCaller();
      } else {
        await _startCallee();
      }
    } catch (e) {
      if (_ended) return _release();                         // hung up while it was starting: just tidy up
      Health.callStep('start failed: ${e.runtimeType}');
      _fail(e is ApiError ? e.message : _mediaError(e));
    }
  }

  Map<String, String> _me = {};

  Future<void> _getMic() async {
    _micStream = await navigator.mediaDevices.getUserMedia({
      'audio': {'echoCancellation': true, 'noiseSuppression': true, 'autoGainControl': true},
      'video': false,
    });
  }

  Future<RTCPeerConnection> _makePc() async {
    if (_ended) throw ApiError('The call has ended.');
    final pc = await createPeerConnection({
      'iceServers': _ice['iceServers'] ?? [],
      'iceTransportPolicy': _ice['iceTransportPolicy'] ?? 'all',
      'bundlePolicy': 'max-bundle',
      'sdpSemantics': 'unified-plan',
    });
    if (_ended) {                                       // hung up meanwhile: this connection is not needed
      unawaited(_closePc(pc, null));
      throw ApiError('The call has ended.');
    }
    _pc = pc;
    _dc = await pc.createDataChannel('ctl', RTCDataChannelInit()
      ..negotiated = true
      ..id = 0
      ..ordered = true);
    _dc!.onDataChannelState = (s) {
      if (s == RTCDataChannelState.RTCDataChannelOpen) {
        _send({'t': 'hello', 'name': _me['name'], 'initials': _me['initials']});
        _sendState();
      }
    };
    _dc!.onMessage = (m) {
      try {
        _onCtl(jsonDecode(m.text) as Map<String, dynamic>);
      } catch (_) {}
    };
    pc.onTrack = _onTrack;
    pc.onIceCandidate = (c) {
      final line = c.candidate ?? '';
      if (line.contains(' typ relay')) _relayCands++;
    };
    pc.onConnectionState = (s) {
      if (_ended) return;
      Health.callStep('line ${s.name.replaceFirst('RTCPeerConnectionState', '').toLowerCase()}');
      if (s == RTCPeerConnectionState.RTCPeerConnectionStateConnected) {
        _connected();
      } else if (s == RTCPeerConnectionState.RTCPeerConnectionStateDisconnected && liveAt != null) {
        _dropped();
        Timer(const Duration(milliseconds: 2500), _recover);
      } else if (s == RTCPeerConnectionState.RTCPeerConnectionStateFailed) {
        if (liveAt == null) {
          // never connected yet: on a slow line the first try often fails — try another path before giving up
          if (_answeredAt != null && DateTime.now().difference(_answeredAt!).inMilliseconds < connectGiveUpMs) {
            _set(CallPhase.connecting, 'Weak connection — trying another way…');
            _rescue(force: true);
          } else {
            hangup('failed');
          }
        } else {
          _dropped();
          _recover();
        }
      }
    };
    return pc;
  }

  Future<void> _startCaller() async {
    _set(CallPhase.ringing, 'Calling…');
    final d = await _act('start', customer > 0 ? {'customer': customer} : {'thread': thread, 'video': video});
    callId = '${(d['call'] as Map)['id']}';
    CallService.know(callId!);
    if (_ended) {                                       // cancelled while TapTap was starting it: end it there too
      _actSure('end', {'reason': 'cancelled'}, 3, true).catchError((_) => <String, dynamic>{});
      return _release();
    }
    _ice = (d['ice'] as Map?)?.cast<String, dynamic>() ?? {};
    peerName = '${d['title'] ?? title}';
    final pc = await _makePc();
    final mic = _micStream!.getAudioTracks().first;
    _tAudio = await pc.addTransceiver(
        track: mic,
        kind: RTCRtpMediaType.RTCRtpMediaTypeAudio,
        init: RTCRtpTransceiverInit(direction: TransceiverDirection.SendRecv, streams: [_micStream!]));
    _tCam = await pc.addTransceiver(
        kind: RTCRtpMediaType.RTCRtpMediaTypeVideo, init: RTCRtpTransceiverInit(direction: TransceiverDirection.SendRecv));
    _tScreen = await pc.addTransceiver(
        kind: RTCRtpMediaType.RTCRtpMediaTypeVideo, init: RTCRtpTransceiverInit(direction: TransceiverDirection.SendRecv));
    final offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await _gathered();
    if (_ended) return _release();
    final local = await pc.getLocalDescription();
    await _actSure('offer', {'desc': {'type': 'offer', 'sdp': local!.sdp}});
    if (_ended) return;
    _set(CallPhase.ringing, 'Ringing $peerName…');
    _pollIn(1000);
  }

  Future<void> _startCallee() async {
    _set(CallPhase.connecting, 'Joining…');
    final d = await _actSure('accept');
    _ice = (d['ice'] as Map?)?.cast<String, dynamic>() ?? {};
    peerName = '${d['from'] ?? peerName}';
    var offer = (d['offer'] as Map?)?.cast<String, dynamic>();
    offer ??= await _waitOffer();
    if (_ended) return _release();
    final pc = await _makePc();
    await pc.setRemoteDescription(RTCSessionDescription(offer['sdp'] as String, offer['type'] as String));
    final ts = await pc.getTransceivers();
    if (ts.length < 3) throw ApiError('This call is from an older TapTap — update the other side.');
    _tAudio = ts[0];
    _tCam = ts[1];
    _tScreen = ts[2];
    // the offer's tracks were announced while it was being applied: now it is known which is the camera, which the screen
    final early = List.of(_early);
    _early.clear();
    for (final e in early) {
      unawaited(_onTrack(e));
    }
    for (final t in ts) {
      await t.setDirection(TransceiverDirection.SendRecv);
    }
    await _tAudio!.sender.replaceTrack(_micStream!.getAudioTracks().first);
    final answer = await pc.createAnswer();
    await pc.setLocalDescription(answer);
    await _gathered();
    if (_ended) return _release();
    final local = await pc.getLocalDescription();
    await _actSure('answer', {'desc': {'type': 'answer', 'sdp': local!.sdp}});
    if (_ended) return;
    _set(CallPhase.connecting, 'Connecting…');
    _watchConnect();
    _pollIn(1500);
  }

  /// The caller's offer, when it was not there yet at "accept". A slow poll is simply tried again.
  Future<Map<String, dynamic>> _waitOffer() async {
    final until = DateTime.now().add(const Duration(seconds: 30));
    while (DateTime.now().isBefore(until) && !_ended) {
      try {
        final d = await Api.I.get('/chat/call/poll/', query: {'id': callId!}, timeout: const Duration(seconds: 10));
        final c = (d['call'] as Map?)?.cast<String, dynamic>() ?? {};
        if (c['offer'] is Map) return (c['offer'] as Map).cast<String, dynamic>();
        if (c['state'] == 'ended') break;
      } on ApiError catch (e) {
        if (!_transient(e)) rethrow;
      }
      await Future.delayed(const Duration(milliseconds: 700));
    }
    throw ApiError('The call ended before it connected.');
  }

  bool get _hasTurn {
    final servers = _ice['iceServers'];
    if (servers is! List) return false;
    return servers.any((x) => x is Map && '${x['urls']}'.contains('turn'));
  }

  /// Wait for this side's network paths (non-trickle: they all travel in the offer / answer). With a TURN relay,
  /// wait for the relay path — the one that works through any NAT — which can take several seconds on a slow line.
  Future<void> _gathered() async {
    final pc = _pc;
    if (pc == null) return;
    _relayCands = 0;
    final t0 = DateTime.now();
    final turn = _hasTurn;
    while (!_ended) {
      if (pc.iceGatheringState == RTCIceGatheringState.RTCIceGatheringStateComplete) return;
      final ms = DateTime.now().difference(t0).inMilliseconds;
      if (turn && _relayCands > 0 && ms >= 1200) return;          // a relay path is in: enough to connect anywhere
      if (ms >= (turn ? gatherMaxMs : gatherMs)) return;
      await Future.delayed(const Duration(milliseconds: 150));
    }
  }

  Future<Map<String, dynamic>> _act(String action, [Map<String, dynamic>? extra]) {
    return Api.I.post('/chat/call/act/', {'action': action, if (callId != null) 'id': callId, ...?extra});
  }

  /// No answer from TapTap in time / no internet for a moment — worth trying again (a refusal from TapTap is not).
  static bool _transient(ApiError e) => e.status == 0 || e.status == 502 || e.status == 503 || e.status == 504;

  /// A signalling step that must get through: tried again on a slow or dropped line instead of ending the call.
  /// (Not used for "start": that would ring twice.)
  Future<Map<String, dynamic>> _actSure(String action, [Map<String, dynamic>? extra, int tries = 5, bool evenIfEnded = false]) async {
    for (var i = 0;; i++) {
      try {
        return await _act(action, extra);
      } on ApiError catch (e) {
        if (!_transient(e) || i >= tries - 1 || (_ended && !evenIfEnded)) rethrow;
        if (!_ended) {
          status = 'Weak connection — trying again…';
          notifyListeners();
        }
        await Future.delayed(Duration(milliseconds: 1000 + 1500 * i));
      }
    }
  }

  // ───────── media in ─────────
  Future<void> _onTrack(RTCTrackEvent e) async {
    if (_ended) return;
    final track = e.track;
    if (track.kind == 'audio') {
      Health.callStep('their voice arrived');
      Helper.setSpeakerphoneOn(speakerOn).catchError((_) {});   // the voice plays natively; this picks the speaker
      return;
    }
    final slot = _slotOf(e);
    if (slot == 0) {
      _early.add(e);                                   // the callee, before its transceivers are known: placed then
      return;
    }
    if (_ended || !_views) return;
    try {
      final s = await createLocalMediaStream('remote$slot-${++_streamSeq}');
      await s.addTrack(track);
      if (_ended || _disposed) {
        unawaited(s.dispose().catchError((_) {}));
        return;
      }
      final old = slot == 2 ? _remoteScreen : _remoteCam;
      if (slot == 2) {
        _remoteScreen = s;
        remoteScreenView.srcObject = s;
      } else {
        _remoteCam = s;
        remoteCamView.srcObject = s;
      }
      if (old != null) unawaited(old.dispose().catchError((_) {}));   // the view moved to the new one first
      Health.callStep('their ${slot == 2 ? 'screen' : 'camera'} arrived');
    } catch (err) {
      Health.callStep('video could not be shown (${err.runtimeType})');
    }
    notifyListeners();
  }

  /// Which video slot a track from the other side belongs to: 1 camera · 2 screen · 0 not known yet (the callee knows
  /// its transceivers only once the offer is applied). The transceivers keep the order audio · camera · screen on both
  /// sides; the track is matched to ours by the receiver it arrived on (its id, its track's id, else the media line) —
  /// without asking the connection for its transceivers (see the class notes: that collided with the plugin).
  int _slotOf(RTCTrackEvent e) {
    final cam = _tCam, screen = _tScreen;
    if (cam == null || screen == null) return 0;
    bool on(RTCRtpTransceiver t) {
      try {
        final r = t.receiver;
        final rid = e.receiver?.receiverId ?? '';
        if (rid.isNotEmpty && rid == r.receiverId) return true;
        final tid = r.track?.id ?? '';
        if (tid.isNotEmpty && tid == e.track.id) return true;
        final mid = e.transceiver?.mid ?? '';
        return mid.isNotEmpty && mid == t.mid;
      } catch (_) {
        return false;
      }
    }
    return on(screen) && !on(cam) ? 2 : 1;             // nothing matched: the camera, as before
  }

  void _onCtl(Map<String, dynamic> m) {
    switch (m['t']) {
      case 'hello':
        if ((m['name'] ?? '').toString().isNotEmpty && caller == false) peerName = '${m['name']}';
        peerInitials = '${m['initials'] ?? peerInitials}';
        break;
      case 'state':
        remoteCam = m['cam'] == true;
        remoteScreen = m['screen'] != null && m['screen'] != false;
        break;
      case 'bye':
        _finish('ended', remote: true);
        return;
      case 'rc-ask':                                   // remote control is for TapTap on a computer, not a phone
        _send({'t': 'rc-no', 'why': 'They are on the TapTap phone app — remote control works from a computer.'});
        break;
    }
    notifyListeners();
  }

  void _send(Map<String, dynamic> m) {
    try {
      if (_dc?.state == RTCDataChannelState.RTCDataChannelOpen) _dc!.send(RTCDataChannelMessage(jsonEncode(m)));
    } catch (_) {}
  }

  void _sendState() => _send({'t': 'state', 'mic': micOn, 'cam': camOn, 'facing': frontCam ? 'user' : 'environment', 'screen': null});

  // ───────── server poll: answer, heartbeat, ended elsewhere, reconnect ─────────
  void _pollIn(int ms) {
    _poll?.cancel();
    _poll = Timer(Duration(milliseconds: ms), _pollNow);
  }

  Future<void> _pollNow() async {
    if (_ended || callId == null) return;
    Map<String, dynamic> c = {};
    try {
      final d = await Api.I.get('/chat/call/poll/', query: {'id': callId!}, timeout: const Duration(seconds: 8));
      c = (d['call'] as Map?)?.cast<String, dynamic>() ?? {};
    } catch (_) {
      return _pollIn(2000);
    }
    if (_ended) return;
    final peer = (c['peer'] as Map?)?.cast<String, dynamic>();
    if (peer != null) {
      if (caller) peerName = '${peer['name']}';
      peerInitials = '${peer['initials'] ?? ''}';
    }
    final cust = (c['customer'] as Map?)?.cast<String, dynamic>();
    if (cust != null) customerCard = cust;
    if (c['state'] == 'ended') return _finish('${c['reason'] ?? 'ended'}', remote: true);
    final pc = _pc;
    try {
      if (caller && pc != null && c['answer'] is Map && await pc.getRemoteDescription() == null && !_ended) {
        final a = (c['answer'] as Map).cast<String, dynamic>();
        _set(CallPhase.connecting, 'Connecting…');
        try {
          await pc.setRemoteDescription(RTCSessionDescription(a['sdp'] as String, a['type'] as String));
          _watchConnect();
        } catch (_) {
          if (!_ended) return hangup('failed');
        }
      }
    } catch (_) {
      if (_ended) return;                                 // the connection closed while this check ran
    }
    if (_ended) return;
    if (caller && c['state'] == 'connecting' && c['answer'] == null && phase == CallPhase.ringing) status = 'Answering…';
    // reconnect (ICE restart)
    if (caller && pc != null && c['reanswer'] is Map) {
      final ra = (c['reanswer'] as Map).cast<String, dynamic>();
      if (ra['gen'] == _rgen && _rgenApplied != _rgen && pc.signalingState == RTCSignalingState.RTCSignalingStateHaveLocalOffer) {
        _rgenApplied = _rgen;
        final desc = (ra['desc'] as Map).cast<String, dynamic>();
        pc.setRemoteDescription(RTCSessionDescription(desc['sdp'] as String, desc['type'] as String)).catchError((_) {
          _rgenApplied = 0;
          _restarting = null;
        });
      }
    }
    if (caller && c['rask'] is num && (c['rask'] as num) > _raskSeen) {
      _raskSeen = (c['rask'] as num).toInt();
      if (liveAt != null) {
        _restarting = null;
        _dropped();
        _restartIce();
      } else if (_answeredAt != null) {           // the other side could not connect yet: offer another path
        _restarting = null;
        _restartIce();
      }
    }
    if (!caller && pc != null && c['reoffer'] is Map) {
      final ro = (c['reoffer'] as Map).cast<String, dynamic>();
      final gen = (ro['gen'] as num?)?.toInt() ?? 0;
      try {
        if (gen > _rgenSeen && !_ended && await pc.getRemoteDescription() != null) {
          _rgenSeen = gen;
          _answerRestart(gen, (ro['desc'] as Map).cast<String, dynamic>());
        }
      } catch (_) {}
    }
    if (_ended) return;
    notifyListeners();
    _pollIn(liveAt == null || phase == CallPhase.reconnecting ? 1000 : 3000);
  }

  // ───────── first connection on a slow line ─────────
  /// Offer and answer are exchanged: watch that the line itself connects, and help it along if it does not.
  void _watchConnect() {
    _answeredAt ??= DateTime.now();
    _connectWatch?.cancel();
    _connectWatch = Timer.periodic(const Duration(seconds: 3), (_) => _checkConnect());
  }

  void _checkConnect() {
    if (_ended || liveAt != null || _answeredAt == null) {
      _connectWatch?.cancel();
      return;
    }
    final ms = DateTime.now().difference(_answeredAt!).inMilliseconds;
    if (ms > connectGiveUpMs) {
      _connectWatch?.cancel();
      hangup('failed');
      return;
    }
    if (ms > connectRescueMs) {
      _set(CallPhase.connecting, 'Weak connection — still connecting…');
      _rescue();
    }
  }

  /// Not connected yet: the caller sends a fresh offer (new paths), the callee asks the caller for one.
  void _rescue({bool force = false}) {
    if (_ended) return;
    _pollIn(500);
    if (caller) {
      if (force) _restarting = null;
      _restartIce();
    } else if (force || _askAt == null || DateTime.now().difference(_askAt!).inMilliseconds > 6000) {
      _askAt = DateTime.now();
      _actSure('reask', null, 2).catchError((_) => <String, dynamic>{});
    }
  }

  // ───────── live / reconnect ─────────
  void _connected() {
    _connectWatch?.cancel();
    _lost?.cancel();
    _lost = null;
    _retry?.cancel();
    _restarting = null;
    if (phase == CallPhase.reconnecting) {
      status = 'Reconnected';
      reconnects++;
    }
    if (liveAt == null) {
      liveAt = DateTime.now();
      _clock = Timer.periodic(const Duration(seconds: 1), (_) => notifyListeners());
      _sendState();
      CallService.connected(callId: callId);
      _statsTimer = Timer.periodic(const Duration(seconds: 2), (_) {
        if (_statsRun != null || _ended) return;         // a slow phone: the last read is still running
        _statsRun = _sampleStats().whenComplete(() => _statsRun = null);
      });
      _watchNetwork();
    }
    _set(CallPhase.live, 'Connected');
  }

  // ───────── how good is the line? ─────────
  static double? _n(dynamic x) => x is num ? x.toDouble() : double.tryParse('$x');

  /// Round trip, lost audio and the path in use, from the connection's own statistics.
  Future<void> _sampleStats() async {
    final pc = _pc;
    if (pc == null || _ended) return;
    try {
      final reports = await pc.getStats();
      if (_ended) return;
      final byId = {for (final r in reports) r.id: r};
      StatsReport? pair;
      for (final r in reports) {
        if (r.type == 'transport') {
          final id = r.values['selectedCandidatePairId'];
          if (id != null && byId[id] != null) pair = byId[id];
        }
      }
      pair ??= reports.where((r) => r.type == 'candidate-pair' && (r.values['nominated'] == true || '${r.values['nominated']}' == 'true') &&
          '${r.values['state']}' == 'succeeded').firstOrNull;
      double? rtt;
      if (pair != null) {
        final x = _n(pair.values['currentRoundTripTime']);
        if (x != null) rtt = x * 1000;
        final local = byId[pair.values['localCandidateId']];
        final remote = byId[pair.values['remoteCandidateId']];
        relayed = '${local?.values['candidateType']}' == 'relay' || '${remote?.values['candidateType']}' == 'relay';
      }
      var lost = 0, recv = 0;
      for (final r in reports) {
        final kind = '${r.values['kind'] ?? r.values['mediaType'] ?? ''}';
        if (r.type == 'inbound-rtp' && kind == 'audio') {
          lost += (_n(r.values['packetsLost']) ?? 0).toInt();
          recv += (_n(r.values['packetsReceived']) ?? 0).toInt();
        }
      }
      // lost audio in the last 2 s (counters only grow; a reconnect can reset them)
      double? lossNow;
      if (_recvAt >= 0 && recv >= _recvAt && lost >= _lostAt) {
        final dl = lost - _lostAt, dr = recv - _recvAt;
        if (dl + dr > 0) lossNow = 100 * dl / (dl + dr);
      }
      _lostAt = lost;
      _recvAt = recv;
      _lostPk = lost;
      _recvPk = recv;
      if (rtt != null) {
        _rttSum += rtt;
        _rttN++;
      }
      final q = rtt == null && lossNow == null
          ? 0
          : ((rtt ?? 0) < 300 && (lossNow ?? 0) < 3)
              ? 3
              : ((rtt ?? 0) < 700 && (lossNow ?? 0) < 10)
                  ? 2
                  : 1;
      final text = [
        if (rtt != null) '${rtt.round()} ms',
        if (lossNow != null && lossNow >= 1) '${lossNow.toStringAsFixed(0)}% lost',
        if (relayed) 'relay',
      ].join(' · ');
      if (q != quality || text != qualityText) {
        if (q != quality && q > 0) Health.callStep('quality ${const ['', 'poor', 'fair', 'good'][q]}', _stats());
        quality = q;
        qualityText = text;
        notifyListeners();
      }
    } catch (_) {
      // statistics are a nicety: never a reason to touch the call
    }
  }

  Map<String, dynamic> _stats() => {
        'secs': elapsed.inSeconds,
        if (_rttN > 0) 'rtt': (_rttSum / _rttN).round(),
        if (_lostPk + _recvPk > 0) 'loss': double.parse((100 * _lostPk / (_lostPk + _recvPk)).toStringAsFixed(2)),
        'path': _rttN > 0 ? (relayed ? 'relay' : 'direct') : null,
        'reconnects': reconnects,
        'video': video || camOn || remoteCam,
      };

  // ───────── Wi-Fi ↔ mobile data ─────────
  /// While live: the phone's own addresses, every 3 s. When they change (Wi-Fi dropped, mobile data took over),
  /// reconnect at once — the old path would otherwise take 10–30 s to be declared dead.
  void _watchNetwork() {
    _netTimer?.cancel();
    if (!_netWatch) return;
    _netTimer = Timer.periodic(const Duration(seconds: 3), (_) async {
      if (_ended || !_netWatch) return;
      try {
        final list = await NetworkInterface.list(includeLoopback: false, type: InternetAddressType.any);
        // which networks are up, and their IPv4 address (IPv6 privacy addresses change by themselves: left out)
        final parts = <String>[
          for (final i in list)
            () {
              final v4 = i.addresses.where((a) => a.type == InternetAddressType.IPv4).map((a) => a.address).toList();
              return v4.isEmpty ? i.name : '${i.name}=${v4.join('+')}';
            }(),
        ]..sort();
        final sig = parts.join(',');
        if (_netSig.isNotEmpty && sig != _netSig && sig.isNotEmpty && !_ended) {
          Health.callStep('network changed');
          networkChanged();
        }
        _netSig = sig;
      } catch (_) {
        _netWatch = false;                                // this phone does not allow it: the line's own checks remain
        _netTimer?.cancel();
      }
    });
  }

  void _dropped() {
    if (_ended) return;
    _set(CallPhase.reconnecting, 'Connection dropped — reconnecting…');
    _lost ??= Timer(const Duration(milliseconds: giveUpMs), () => hangup('lost'));
    _pollIn(800);
  }

  Future<void> _recover() async {
    final pc = _pc;
    if (_ended || pc == null || liveAt == null) return;
    if (pc.connectionState == RTCPeerConnectionState.RTCPeerConnectionStateConnected) return;
    _dropped();
    if (caller) {
      _restartIce();
    } else if (_askAt == null || DateTime.now().difference(_askAt!).inMilliseconds > 4000) {
      _askAt = DateTime.now();
      _act('reask').catchError((_) => <String, dynamic>{});
    }
    _retry?.cancel();
    _retry = Timer(const Duration(seconds: 8), () {
      _restarting = null;
      _recover();
    });
  }

  /// Reconnect after a network change (Wi-Fi ↔ mobile data).
  void networkChanged() {
    if (_ended || liveAt == null) return;
    reconnects++;
    _pollIn(0);
    if (caller) {
      _restarting = null;
      _restartIce();
    } else {
      _askAt = DateTime.now();
      _act('reask').catchError((_) => <String, dynamic>{});
    }
  }

  Future<void> _restartIce() async {
    final pc = _pc;
    if (pc == null || _ended) return;
    if (_restarting != null && DateTime.now().difference(_restarting!).inMilliseconds < 7500) return;
    _restarting = DateTime.now();
    final gen = ++_rgen;
    try {
      final o = await pc.createOffer({'iceRestart': true});
      await pc.setLocalDescription(o);
      await _gathered();
      if (gen != _rgen || _ended) return;
      final local = await pc.getLocalDescription();
      await _act('reoffer', {'gen': gen, 'desc': {'type': 'offer', 'sdp': local!.sdp}});
    } catch (_) {
      _restarting = null;
    }
  }

  Future<void> _answerRestart(int gen, Map<String, dynamic> desc) async {
    final pc = _pc;
    if (pc == null || _ended) return;
    try {
      if (pc.signalingState == RTCSignalingState.RTCSignalingStateHaveLocalOffer) {
        await pc.setLocalDescription(RTCSessionDescription('', 'rollback'));
      }
      await pc.setRemoteDescription(RTCSessionDescription(desc['sdp'] as String, desc['type'] as String));
      final a = await pc.createAnswer();
      await pc.setLocalDescription(a);
      await _gathered();
      if (_ended || gen != _rgenSeen) return;
      final local = await pc.getLocalDescription();
      await _act('reanswer', {'gen': gen, 'desc': {'type': 'answer', 'sdp': local!.sdp}});
    } catch (_) {
      _rgenSeen = 0;                                   // try this generation again on the next poll
    }
  }

  // ───────── buttons ─────────
  void toggleMic() {
    micOn = !micOn;
    for (final t in _micStream?.getAudioTracks() ?? <MediaStreamTrack>[]) {
      t.enabled = micOn;
    }
    _sendState();
    notifyListeners();
  }

  Future<void> toggleSpeaker() async {
    if (_ended) return;
    speakerOn = !speakerOn;
    try {
      await Helper.setSpeakerphoneOn(speakerOn);
    } catch (_) {}
    notifyListeners();
  }

  /// Show your camera (e.g. point it at the router so a colleague can see the lights).
  Future<void> toggleCamera() async {
    if (_tCam == null || _ended || _camBusy) return;
    _camBusy = true;                                    // one change at a time: a double tap opened the camera twice
    try {
      if (camOn) {
        final cam = _camStream;
        _camStream = null;
        camOn = false;
        if (_views) localView.srcObject = null;          // the view lets go first
        try {
          await _tCam!.sender.replaceTrack(null);
        } catch (_) {}
        for (final t in cam?.getTracks() ?? <MediaStreamTrack>[]) {
          try {
            await t.stop();
          } catch (_) {}
        }
        try {
          await cam?.dispose();
        } catch (_) {}
        Health.callStep('camera off');
      } else {
        try {
          final cam = await navigator.mediaDevices.getUserMedia({
            'audio': false,
            'video': {'facingMode': frontCam ? 'user' : 'environment', 'width': 640, 'height': 480, 'frameRate': 24},
          });
          if (_ended) {
            for (final t in cam.getTracks()) {
              await t.stop();
            }
            await cam.dispose();
            return;
          }
          _camStream = cam;
          await _tCam!.sender.replaceTrack(cam.getVideoTracks().first);
          if (_views) localView.srcObject = cam;
          camOn = true;
          Health.callStep('camera on');
          unawaited(CallService.keep(video: true));        // the call service now keeps the camera too
          if (!speakerOn) await toggleSpeaker();          // a video call is held away from the ear
        } catch (e) {
          error = _mediaError(e);
        }
      }
      _sendState();
      notifyListeners();
    } finally {
      _camBusy = false;
    }
  }

  bool _camBusy = false;

  Future<void> flipCamera() async {
    if (_ended) return;
    frontCam = !frontCam;
    final t = _camStream?.getVideoTracks().firstOrNull;
    try {
      if (t != null) await Helper.switchCamera(t);
    } catch (_) {}
    _sendState();
    notifyListeners();
  }

  /// Hang up from this phone.
  Future<void> hangup([String why = 'ended']) => _finish(why);

  Future<void> _finish(String why, {bool remote = false}) async {
    if (_ended) return;
    _ended = true;
    reason = why;
    Health.callStep('end: $why${remote ? ' (other side)' : ''}');
    Sounds.ringback(false);
    if (!remote) {
      _send({'t': 'bye'});
      if (callId != null) {
        // tell TapTap without holding the screen on a slow line; tried again if it does not get through
        _actSure('end', {'reason': why}, 4, true).catchError((_) => <String, dynamic>{});
      }
    }
    for (final t in [_poll, _connectWatch, _lost, _retry, _clock, _statsTimer, _netTimer]) {
      t?.cancel();
    }
    final summary = <String, dynamic>{..._stats(), 'end': why, 'remote': remote, 'caller': caller};
    unawaited(CallService.atEar(false));
    await _release();
    WakelockPlus.disable().catchError((_) {});
    unawaited(CallService.end());
    Health.callEnded(summary);
    _set(CallPhase.ended, _endText(why));
  }

  /// Let go of everything the call holds — safe to run again (whatever was made after the first run is closed too).
  /// Order matters: the video views drop their streams, the tracks stop, then the connection closes and is disposed.
  Future<void> _release() async {
    if (_views && !_viewsGone) {
      for (final v in [remoteCamView, remoteScreenView, localView]) {
        try {
          v.srcObject = null;
        } catch (_) {}
      }
    }
    final mine = [_micStream, _camStream];
    final theirs = [_remoteCam, _remoteScreen];
    _micStream = _camStream = _remoteCam = _remoteScreen = null;
    for (final s in mine) {
      if (s == null) continue;
      for (final t in s.getTracks()) {
        try {
          await t.stop();
        } catch (_) {}
      }
      try {
        await s.dispose();
      } catch (_) {}
    }
    for (final s in theirs) {
      try {
        await s?.dispose();                            // only our wrapper: the tracks belong to the connection
      } catch (_) {}
    }
    final pc = _pc, dc = _dc;
    _pc = null;
    _dc = null;
    _tAudio = _tCam = _tScreen = null;
    _early.clear();
    // nothing of this call reacts any more to what the connection reports while it closes
    try {
      dc?.onMessage = null;
      dc?.onDataChannelState = null;
      pc?.onTrack = null;
      pc?.onIceCandidate = null;
      pc?.onConnectionState = null;
    } catch (_) {}
    // a statistics read still under way finishes before the connection closes under it
    final reading = _statsRun;
    if (reading != null) {
      try {
        await reading.timeout(const Duration(seconds: 2));
      } catch (_) {}
    }
    await _closePc(pc, dc);
  }

  static Future<void> _closePc(RTCPeerConnection? pc, RTCDataChannel? dc) async {
    try {
      await dc?.close();
    } catch (_) {}
    try {
      await pc?.close();
    } catch (_) {}
    if (pc == null) return;
    // what closing set off on WebRTC's own threads (the last state changes) runs while the connection still exists
    await Future.delayed(const Duration(milliseconds: 400));
    try {
      await pc.dispose();                              // close alone kept the native connection (and its threads)
    } catch (_) {}
  }

  String _endText(String why) {
    final talk = liveAt == null ? '' : ' · ${_fmt(elapsed)}';
    switch (why) {
      case 'missed':
        return 'No answer$talk';
      case 'declined':
        return 'Declined';
      case 'cancelled':
        return 'Cancelled';
      case 'lost':
        return 'The line dropped$talk';
      case 'failed':
        return 'Could not connect';
      case 'gone':
        return 'The call has ended';
      default:
        return 'Call ended$talk';
    }
  }

  static String _fmt(Duration d) => '${d.inMinutes}:${(d.inSeconds % 60).toString().padLeft(2, '0')}';
  String get clock => _fmt(elapsed);

  void _fail(String msg) {
    error = msg;
    _finish('failed');
  }

  String _mediaError(Object e) {
    final s = '$e';
    if (s.contains('Permission') || s.contains('NotAllowed')) return 'Allow the microphone for TapTap in your phone settings.';
    if (s.contains('NotFound')) return 'No microphone was found.';
    return 'Could not start the call. ${s.length < 120 ? s : ''}';
  }

  void _set(CallPhase p, String s) {
    if (p != phase) Health.callStep('phase ${p.name}');
    phase = p;
    status = s;
    if (caller) Sounds.ringback(p == CallPhase.ringing && callId != null);   // "tuu… tuu…" while it rings there
    notifyListeners();
  }

  bool get ended => _ended;

  /// A voice call on the earpiece: the screen goes dark while the phone is at the ear, lights up when it is not.
  /// Not with the speaker on, a camera on either side, or once the call has ended.
  void _earCheck() {
    final on = !_ended &&
        !speakerOn &&
        !video &&
        !camOn &&
        !remoteCam &&
        !remoteScreen &&
        (phase == CallPhase.ringing || phase == CallPhase.connecting || phase == CallPhase.live || phase == CallPhase.reconnecting);
    unawaited(CallService.atEar(on));
  }

  @override
  void notifyListeners() {
    _earCheck();                                       // every change of the call passes here (deduplicated there)
    if (!_disposed) super.notifyListeners();
  }

  /// The call screen closed. The call ends (if it has not), everything is let go — and only THEN the video views
  /// are disposed: disposing a view while its track still delivers frames crashes in native code.
  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    final views = _views;
    unawaited(() async {
      try {
        await _finish(reason.isEmpty ? 'ended' : reason);
        await _release();
      } catch (_) {}
      if (!views) return;
      _viewsGone = true;
      for (final v in [remoteCamView, remoteScreenView, localView]) {
        try {
          await v.dispose();
        } catch (_) {}
      }
    }());
    super.dispose();
  }
}

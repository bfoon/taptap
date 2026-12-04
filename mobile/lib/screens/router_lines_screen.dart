import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app/api.dart';
import '../app/format.dart';
import '../data/store.dart';
import '../widgets/common.dart';

/// Internet lines of one router — the website's "Speed & main line" (server: core/line_speed.py,
/// core/views_mobile_lines.py):
///
/// * each line's download and upload right now (two gateways, two speeds), with a 3-minute sparkline;
/// * speed tests — each line on its own from the router to the internet, and TapTap ↔ router;
/// * the main line: "I choose" (make a line main, after seeing what will happen) or "Automatic" (the fastest
///   working line); a line that is down, untested, too slow or losing pings cannot be main — TapTap says why;
/// * advice, most urgent first, with a button when there is one.
Future<void> openRouterLines(BuildContext context, {required int routerId, required String routerName}) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => RouterLinesScreen(routerId: routerId, routerName: routerName)));

String linesPath(int routerId) => '/api/mobile/v1/routers/$routerId/lines/';

/// Mbit/s as people read them: one decimal under 10, whole numbers above.
String mbpsText(dynamic v) {
  if (v == null) return '–';
  final d = toD(v);
  return d < 10 ? d.toStringAsFixed(1) : d.round().toString();
}

const lineColors = [Color(0xFF3B82F6), Color(0xFF16A34A), Color(0xFFF59E0B), Color(0xFF8B5CF6), Color(0xFFE5484D), Color(0xFF0EA5A4)];

const roleLabels = {
  'main': 'MAIN',
  'backup': 'BACKUP',
  'resting': 'MAIN · DOWN',
  'off': 'DOWN',
  'shared': 'SHARING',
  'spare': 'NOT USED',
};

class RouterLinesScreen extends StatefulWidget {
  const RouterLinesScreen({super.key, required this.routerId, required this.routerName});
  final int routerId;
  final String routerName;
  @override
  State<RouterLinesScreen> createState() => _RouterLinesScreenState();
}

class _RouterLinesScreenState extends State<RouterLinesScreen> {
  Map<String, dynamic>? _d;
  String? _err;
  Timer? _live;
  Timer? _watch;
  final Map<String, List<double>> _hist = {};
  List<int> _watching = [];
  int? _phoneMs;
  final Set<String> _busy = {};

  String get _path => linesPath(widget.routerId);
  bool get _manage => (_d?['can'] as Map?)?['manage'] == true;
  List<Map<String, dynamic>> get _lines => asMaps(_d?['lines']);
  Map<String, dynamic> get _main => (_d?['main'] as Map?)?.cast<String, dynamic>() ?? const {};
  bool get _running => _d?['running'] == true || _watching.isNotEmpty;
  String get _name => '${(_d?['router'] as Map?)?['name'] ?? widget.routerName}';

  @override
  void initState() {
    super.initState();
    _d = Store.I.peek(_path);                         // saved on the phone: shown at once
    _seed();
    _load();
    _ping();
    _live = Timer.periodic(const Duration(seconds: 5), (_) => _pulse());
  }

  @override
  void dispose() {
    _live?.cancel();
    _watch?.cancel();
    super.dispose();
  }

  void _seed() {
    for (final l in _lines) {
      final h = _hist.putIfAbsent('${l['interface']}', () => <double>[]);
      if (h.isEmpty) h.add(toD(l['rx_mbps']));
    }
  }

  void _toast(String m, {bool error = false}) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
      content: Text(m),
      behavior: SnackBarBehavior.floating,
      duration: Duration(seconds: error ? 8 : 5),
      backgroundColor: error ? Theme.of(context).colorScheme.error : null,
    ));
  }

  Future<void> _load() async {
    try {
      final d = await Store.I.fetch(_path, timeout: const Duration(seconds: 40));
      if (!mounted) return;
      setState(() {
        _d = d;
        _err = null;
        _seed();
      });
      if (d['running'] == true && _watching.isEmpty) _watchRunning();
    } on ApiError catch (e) {
      if (mounted && !(e.status == 0 && _d != null)) setState(() => _err = e.message);
    }
  }

  /// Phone → TapTap: how long one tiny answer takes.
  Future<void> _ping() async {
    final sw = Stopwatch()..start();
    try {
      await Api.I.get(_path, query: {'ping': '1'}, timeout: const Duration(seconds: 10));
      if (mounted) setState(() => _phoneMs = sw.elapsedMilliseconds);
    } on ApiError catch (_) {}
  }

  Future<void> _pulse() async {
    if (!mounted || _d == null) return;
    try {
      final d = await Api.I.get('${_path}live/', timeout: const Duration(seconds: 12));
      if (!mounted || _d == null) return;
      final rates = (d['rates'] as Map?)?.cast<String, dynamic>() ?? const {};
      setState(() {
        for (final l in asMaps(_d!['lines'])) {
          final r = (rates['${l['interface']}'] as Map?)?.cast<String, dynamic>();
          if (r == null) continue;
          l['rx_mbps'] = toD(r['rx_mbps']);
          l['tx_mbps'] = toD(r['tx_mbps']);
          final h = _hist.putIfAbsent('${l['interface']}', () => <double>[]);
          h.add(toD(r['rx_mbps']));
          if (h.length > 36) h.removeAt(0);
        }
        _d = Map<String, dynamic>.from(_d!);
      });
      final running = asMaps(d['running']);
      if (running.isNotEmpty && _watching.isEmpty) {
        _watching = running.map((t) => toI(t['id'])).toList();
        _watchTests();
      }
    } on ApiError catch (_) {}
  }

  Future<void> _watchRunning() async {
    try {
      final d = await Api.I.get('${_path}live/');
      final running = asMaps(d['running']);
      if (running.isNotEmpty && mounted) {
        _watching = running.map((t) => toI(t['id'])).toList();
        _watchTests();
      }
    } on ApiError catch (_) {}
  }

  void _watchTests({void Function(List<Map<String, dynamic>> tests)? then}) {
    _watch?.cancel();
    if (_watching.isEmpty) return;
    _watch = Timer(const Duration(milliseconds: 2500), () async {
      if (!mounted) return;
      try {
        final d = await Api.I.get('${_path}tests/', query: {'ids': _watching.join(',')});
        final tests = asMaps(d['tests']);
        if (tests.any((t) => t['running'] == true)) {
          _watchTests(then: then);
          return;
        }
        _watching = [];
        for (final t in tests) {
          final note = '${t['note'] ?? ''}';
          if (note.isNotEmpty) _toast(t['kind'] == 'reach' ? 'TapTap ↔ router: $note' : note, error: t['ok'] != true);
        }
        HapticFeedback.mediumImpact();
        await _load();
        if (then != null) then(tests);
      } on ApiError catch (_) {
        _watchTests(then: then);
      }
    });
  }

  Future<void> _test(String what, {String iface = '', void Function(List<Map<String, dynamic>> tests)? then}) async {
    final key = 'test$what$iface';
    if (_busy.contains(key) || _running) return;
    setState(() => _busy.add(key));
    try {
      final d = await Api.I.post(_path, {'action': 'test', 'what': what, if (iface.isNotEmpty) 'interface': iface});
      HapticFeedback.selectionClick();
      _toast('${d['message'] ?? 'Testing…'}');
      final tests = asMaps(d['tests']);
      _watching = tests.map((t) => toI(t['id'])).toList();
      if (_d != null) {
        setState(() {
          _d = Map<String, dynamic>.from(_d!)..['running'] = true;
          for (final l in asMaps(_d!['lines'])) {
            for (final t in tests) {
              if ('${t['interface']}' == '${l['interface']}') l['running'] = t;
            }
          }
        });
      }
      _watchTests(then: then);
    } on ApiError catch (e) {
      _toast(e.message, error: true);
    } finally {
      if (mounted) setState(() => _busy.remove(key));
    }
  }

  Future<void> _makeMain(String iface) async {
    final key = 'main$iface';
    if (_busy.contains(key)) return;
    setState(() => _busy.add(key));
    Map<String, dynamic> p;
    try {
      p = await Api.I.get('${_path}main/', query: {'interface': iface});
    } on ApiError catch (e) {
      _toast(e.message, error: true);
      if (mounted) setState(() => _busy.remove(key));
      return;
    }
    if (mounted) setState(() => _busy.remove(key));
    if (!mounted) return;
    final label = '${p['label'] ?? iface}';
    final verdict = (p['verdict'] as Map?)?.cast<String, dynamic>() ?? const {};
    if (p['already'] == true) {
      _toast('$label is already the main line.');
      return;
    }
    if (verdict['state'] == 'untested') {
      final go = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
          icon: const Icon(Icons.speed),
          title: Text('Test $label first?'),
          content: const Text('TapTap needs its speed before it can be the main line. Test it now — if it is fast enough, '
              'you can make it main right after.'),
          actions: [
            TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(c, true), child: Text('Test $label')),
          ],
        ),
      );
      if (go == true) {
        await _test('line', iface: iface, then: (tests) {
          if (tests.isNotEmpty && tests.first['ok'] == true && mounted) _makeMain(iface);
        });
      }
      return;
    }
    if (p['can'] != true) {
      _toast('${verdict['text'] ?? 'This line cannot be the main line.'}', error: true);
      return;
    }
    final effects = (p['effects'] as List? ?? const []).map((e) => '$e').toList();
    final ok = await showModalBottomSheet<bool>(
      context: context,
      showDragHandle: true,
      isScrollControlled: true,
      builder: (c) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 16),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Make $label the main line?', style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w900)),
            const SizedBox(height: 10),
            for (final e in effects)
              Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  const Padding(padding: EdgeInsets.only(top: 2), child: Icon(Icons.check_circle_outline, size: 17)),
                  const SizedBox(width: 8),
                  Expanded(child: Text(e, style: const TextStyle(fontSize: 13.5, height: 1.3))),
                ]),
              ),
            if (verdict['state'] == 'weaker') ...[
              const SizedBox(height: 4),
              Text('${verdict['text']}', style: const TextStyle(fontSize: 13, color: Color(0xFFB45309), fontWeight: FontWeight.w600)),
            ],
            const SizedBox(height: 14),
            Row(children: [
              Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel'))),
              const SizedBox(width: 10),
              Expanded(child: FilledButton.icon(onPressed: () => Navigator.pop(c, true), icon: const Icon(Icons.alt_route), label: Text('Make $label main'))),
            ]),
          ]),
        ),
      ),
    );
    if (ok != true) return;
    await _post(key, {'action': 'main', 'interface': iface});
  }

  Future<void> _post(String key, Map<String, dynamic> body) async {
    if (!mounted) return;
    setState(() => _busy.add(key));
    try {
      final d = await Api.I.post(_path, body, const Duration(seconds: 90));
      HapticFeedback.selectionClick();
      _toast('${d['message'] ?? 'Done.'}');
      await Future<void>.delayed(const Duration(milliseconds: 1200));
      await _load();
    } on ApiError catch (e) {
      _toast(e.message, error: true);
    } finally {
      if (mounted) setState(() => _busy.remove(key));
    }
  }

  Future<void> _setMode(String mode) async {
    if ('${_main['mode'] ?? 'manual'}' == mode) return;
    if (mode == 'manual') {
      await _post('mode', {'action': 'manual'});
      return;
    }
    final lines = _lines.length;
    var retest = toI(_main['retest_hours']);
    final hours = ((_d?['limits'] as Map?)?['retest_choices'] as List? ?? const [0, 6, 12, 24]).map(toI).toList();
    final minMain = mbpsText((_d?['limits'] as Map?)?['min_main_mbps'] ?? 2);
    final ok = await showModalBottomSheet<bool>(
      context: context,
      showDragHandle: true,
      isScrollControlled: true,
      builder: (c) => StatefulBuilder(
        builder: (c, set) => SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 16),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
              const Text('Let TapTap choose the main line?', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w900)),
              const SizedBox(height: 10),
              for (final t in [
                'The fastest working line (tested) becomes the main line; the others wait as backups.',
                'TapTap switches only when another line is clearly faster (1.5×), at most every 30 minutes, with the safety timer.',
                'A line under $minMain Mbit/s, or one losing pings, is never made main.',
                'When the main line fails, the router moves customers to the next one within seconds — it does not wait for TapTap.',
              ])
                Padding(
                  padding: const EdgeInsets.only(bottom: 6),
                  child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    const Padding(padding: EdgeInsets.only(top: 2), child: Icon(Icons.auto_awesome, size: 16)),
                    const SizedBox(width: 8),
                    Expanded(child: Text(t, style: const TextStyle(fontSize: 13.5, height: 1.3))),
                  ]),
                ),
              const SizedBox(height: 8),
              const Text('Speed tests', style: TextStyle(fontWeight: FontWeight.w800)),
              const SizedBox(height: 6),
              Wrap(spacing: 8, runSpacing: 6, children: [
                for (final h in hours)
                  ChoiceChip(
                    label: Text(h == 0 ? 'Only when I test' : 'Every $h h · ~${(26 * lines * 24 / h).round()} MB/day'),
                    selected: retest == h,
                    onSelected: (_) => set(() => retest = h),
                  ),
              ]),
              const SizedBox(height: 14),
              Row(children: [
                Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel'))),
                const SizedBox(width: 10),
                Expanded(child: FilledButton.icon(onPressed: () => Navigator.pop(c, true), icon: const Icon(Icons.auto_awesome), label: const Text('Turn on'))),
              ]),
            ]),
          ),
        ),
      ),
    );
    if (ok != true) return;
    await _post('mode', {'action': 'auto', 'retest_hours': retest});
  }

  void _advice(Map<String, dynamic> a) {
    final act = (a['action'] as Map?)?.cast<String, dynamic>();
    if (act == null) return;
    final iface = '${act['interface'] ?? ''}';
    if (act['kind'] == 'main') {
      _makeMain(iface);
    } else if (act['kind'] == 'test') {
      _test(iface.isEmpty ? 'all' : 'line', iface: iface);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final lines = _lines;
    final auto = '${_main['mode']}' == 'auto';
    final advice = asMaps(_d?['advice']);
    final history = asMaps(_main['history']);
    final carrying = lines.where((l) => l['carrying'] == true).toList();
    return Scaffold(
      appBar: AppBar(
        title: Text('Internet lines · $_name', overflow: TextOverflow.ellipsis),
        actions: [IconButton(tooltip: 'Refresh', onPressed: _load, icon: const Icon(Icons.refresh))],
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 110), children: [
          if (_err != null) ErrorCard(message: _err!, onRetry: _load),
          if (_d == null && _err == null) ...[const SkeletonCard(height: 90), const SizedBox(height: 12), const SkeletonCard(height: 200)],
          if (_d != null) ...[
            if ('${_d!['stale'] ?? ''}'.isNotEmpty) ...[
              InfoCard(icon: Icons.history, title: 'Showing the last copy', text: '${_d!['stale']}'),
              const SizedBox(height: 8),
            ],
            RoadStrip(
              phoneMs: _phoneMs,
              reach: (_d!['reach'] as Map?)?.cast<String, dynamic>(),
              routerName: _name,
              carrying: carrying.isEmpty ? null : carrying.first,
              onTest: _manage && !_running ? () => _test('reach') : null,
            ),
            const SizedBox(height: 12),
            if (lines.length > 1 && _manage) ...[
              Row(children: [
                Expanded(
                  child: SegmentedButton<String>(
                    segments: const [
                      ButtonSegment(value: 'manual', label: Text('I choose'), icon: Icon(Icons.touch_app_outlined)),
                      ButtonSegment(value: 'auto', label: Text('Automatic'), icon: Icon(Icons.auto_awesome)),
                    ],
                    selected: {auto ? 'auto' : 'manual'},
                    onSelectionChanged: _busy.contains('mode') ? null : (s) => _setMode(s.first),
                  ),
                ),
              ]),
              if (auto && '${_main['note'] ?? ''}'.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: Text('${_main['note']}', style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
                ),
              const SizedBox(height: 12),
            ],
            if (lines.isEmpty)
              const InfoCard(icon: Icons.cable, title: 'No internet line yet', text: 'TapTap does not see an internet line on this router yet.')
            else
              for (var i = 0; i < lines.length; i++) ...[
                LineSpeedTile(
                  line: lines[i],
                  color: lineColors[i % lineColors.length],
                  history: _hist['${lines[i]['interface']}'] ?? const [],
                  canChooseMain: lines.length > 1 && _manage && _d!['pending'] != true,
                  busyTest: _running,
                  busyMain: _busy.contains('main${lines[i]['interface']}'),
                  onTest: _manage ? () => _test('line', iface: '${lines[i]['interface']}') : null,
                  onMain: _manage ? () => _makeMain('${lines[i]['interface']}') : null,
                ),
                const SizedBox(height: 10),
              ],
            if (_manage && lines.isNotEmpty)
              FilledButton.icon(
                onPressed: _running ? null : () => _test('all'),
                icon: _running
                    ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                    : const Icon(Icons.speed),
                label: Text(_running ? 'Testing…' : (lines.length > 1 ? 'Test all lines' : 'Test the line')),
              ),
            if (_d!['pending'] == true) ...[
              const SizedBox(height: 8),
              Text('An Internet lines change is on its way to the router — the main-line buttons come back once it is confirmed.',
                  style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
            ],
            if (advice.isNotEmpty) ...[
              const SizedBox(height: 16),
              const Text('Advice', style: TextStyle(fontSize: 15.5, fontWeight: FontWeight.w800)),
              const SizedBox(height: 8),
              for (final a in advice) ...[
                AdviceTile(item: a, onAction: _manage && a['action'] != null ? () => _advice(a) : null),
                const SizedBox(height: 8),
              ],
            ],
            if (history.isNotEmpty) ...[
              const SizedBox(height: 8),
              SectionCard(
                title: 'Main line changes',
                child: Column(children: [
                  for (final h in history)
                    ListTile(
                      dense: true,
                      contentPadding: EdgeInsets.zero,
                      leading: Icon(h['mode'] == 'auto' ? Icons.auto_awesome : Icons.touch_app_outlined, size: 20),
                      title: Text('${h['label']}', style: const TextStyle(fontWeight: FontWeight.w700)),
                      subtitle: Text([whenText(h['at']), '${h['by'] ?? ''}', '${h['why'] ?? ''}'].where((x) => x.isNotEmpty).join(' · '),
                          style: const TextStyle(fontSize: 12)),
                    ),
                ]),
              ),
            ],
          ],
        ]),
      ),
    );
  }
}

/// You → TapTap → router → internet: each hop as measured.
class RoadStrip extends StatelessWidget {
  const RoadStrip({super.key, this.phoneMs, this.reach, required this.routerName, this.carrying, this.onTest});
  final int? phoneMs;
  final Map<String, dynamic>? reach;
  final String routerName;
  final Map<String, dynamic>? carrying;
  final VoidCallback? onTest;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final r = reach;
    String routerHop;
    if (r == null) {
      routerHop = 'not measured';
    } else if (r['running'] == true) {
      routerHop = 'testing…';
    } else if (r['ok'] == true) {
      final ms = r['api_ms'] ?? r['ms'];
      routerHop = [if (ms != null) '${toI(ms)} ms', if (r['mbps'] != null) '${mbpsText(r['mbps'])} Mbit/s'].join(' · ');
      if (routerHop.isEmpty) routerHop = 'answers';
    } else {
      routerHop = 'not reached';
    }
    final test = (carrying?['test'] as Map?)?.cast<String, dynamic>();
    final netHop = carrying == null ? '?' : (test == null ? 'not tested' : '${mbpsText(test['mbps'])} Mbit/s');
    final via = carrying == null ? '' : ' (${carrying!['label']})';
    Widget node(IconData i, String t) => SizedBox(
          width: 58,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            CircleAvatar(radius: 16, backgroundColor: cs.primaryContainer, child: Icon(i, size: 17, color: cs.onPrimaryContainer)),
            const SizedBox(height: 3),
            Text(t, textAlign: TextAlign.center, maxLines: 1, overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 10.5, fontWeight: FontWeight.w700)),
          ]),
        );
    Widget wire() => Expanded(
          child: Padding(
            padding: const EdgeInsets.only(bottom: 16),
            child: Container(height: 2, decoration: BoxDecoration(color: cs.primary.withValues(alpha: .45), borderRadius: BorderRadius.circular(2))),
          ),
        );
    Widget hop(String from, String value) => Padding(
          padding: const EdgeInsets.only(top: 6),
          child: Row(children: [
            Icon(Icons.arrow_right_alt, size: 18, color: cs.primary),
            const SizedBox(width: 4),
            Expanded(child: Text(from, style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant), overflow: TextOverflow.ellipsis)),
            Text(value, style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w800)),
          ]),
        );
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 12, 12, 6),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            node(Icons.smartphone, 'This phone'),
            wire(),
            node(Icons.cloud_outlined, 'TapTap'),
            wire(),
            node(Icons.router_outlined, routerName),
            wire(),
            node(Icons.public, 'Internet'),
          ]),
          const SizedBox(height: 4),
          hop('This phone → TapTap', phoneMs == null ? '…' : '$phoneMs ms'),
          hop('TapTap → $routerName', routerHop),
          hop('$routerName → internet$via', netHop),
          if (onTest != null)
            Align(
              alignment: Alignment.centerRight,
              child: TextButton.icon(onPressed: onTest, icon: const Icon(Icons.swap_horiz, size: 18), label: const Text('Test TapTap ↔ router')),
            ),
        ]),
      ),
    );
  }
}

/// One internet line: live speed, how full it is, tested speed, may it be main.
class LineSpeedTile extends StatelessWidget {
  const LineSpeedTile({
    super.key,
    required this.line,
    required this.color,
    this.history = const [],
    this.canChooseMain = false,
    this.busyTest = false,
    this.busyMain = false,
    this.onTest,
    this.onMain,
  });
  final Map<String, dynamic> line;
  final Color color;
  final List<double> history;
  final bool canChooseMain, busyTest, busyMain;
  final VoidCallback? onTest, onMain;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final dark = Theme.of(context).brightness == Brightness.dark;
    final up = line['up'] == true;
    final role = '${line['role'] ?? ''}';
    final verdict = (line['verdict'] as Map?)?.cast<String, dynamic>() ?? const {};
    final test = (line['test'] as Map?)?.cast<String, dynamic>();
    final last = (line['last_test'] as Map?)?.cast<String, dynamic>();
    final running = (line['running'] as Map?)?.cast<String, dynamic>();
    final cap = line['capacity'] == null ? null : toD(line['capacity']);
    final rx = toD(line['rx_mbps']);
    final load = cap == null || cap <= 0 ? null : (rx / cap).clamp(0.0, 1.0);
    final state = '${verdict['state'] ?? ''}';
    final good = state == 'good';
    final warn = state == 'weaker';
    final bad = state == 'slow' || state == 'lossy' || state == 'down';
    final vBg = good
        ? (dark ? const Color(0xFF123024) : const Color(0xFFEAF7F0))
        : warn
            ? (dark ? const Color(0xFF2E2410) : const Color(0xFFFFF7E6))
            : bad
                ? (dark ? const Color(0xFF321A1E) : const Color(0xFFFDEEEE))
                : cs.surfaceContainerHighest;
    final vFg = good
        ? (dark ? const Color(0xFFB8ECD0) : const Color(0xFF14583A))
        : warn
            ? (dark ? const Color(0xFFF3D8A0) : const Color(0xFF7A4F00))
            : bad
                ? (dark ? const Color(0xFFF6C6C6) : const Color(0xFF8D2424))
                : cs.onSurfaceVariant;
    final isMain = role == 'main';
    final Widget mainIcon = busyMain
        ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
        : Icon(state == 'untested' && up ? Icons.play_arrow : Icons.alt_route, size: 18);
    final Widget mainLabel = Text(state == 'untested' && up ? 'Test & make main' : 'Make main');
    return Card(
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(18),
        side: BorderSide(color: isMain ? color : cs.outlineVariant, width: isMain ? 1.6 : 1),
      ),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 10),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Container(width: 10, height: 10, decoration: BoxDecoration(color: up ? const Color(0xFF16A34A) : cs.error, shape: BoxShape.circle)),
            const SizedBox(width: 8),
            Expanded(
              child: Text.rich(
                TextSpan(children: [
                  TextSpan(text: '${line['label']}', style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 15.5)),
                  TextSpan(text: '  ${line['interface']}', style: TextStyle(fontSize: 11.5, color: cs.onSurfaceVariant, fontFamily: 'monospace')),
                ]),
                overflow: TextOverflow.ellipsis,
              ),
            ),
            if (role.isNotEmpty)
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(color: isMain ? color : cs.surfaceContainerHighest, borderRadius: BorderRadius.circular(99)),
                child: Text(roleLabels[role] ?? role.toUpperCase(),
                    style: TextStyle(fontSize: 10.5, fontWeight: FontWeight.w900, letterSpacing: .4, color: isMain ? Colors.white : cs.onSurfaceVariant)),
              ),
          ]),
          const SizedBox(height: 10),
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            _Speed(icon: Icons.arrow_downward, value: mbpsText(line['rx_mbps']), color: color),
            const SizedBox(width: 16),
            _Speed(icon: Icons.arrow_upward, value: mbpsText(line['tx_mbps']), color: cs.onSurfaceVariant),
            const SizedBox(width: 6),
            Padding(padding: const EdgeInsets.only(bottom: 3), child: Text('Mbit/s now', style: TextStyle(fontSize: 11, color: cs.onSurfaceVariant))),
          ]),
          if (history.length > 1) ...[
            const SizedBox(height: 6),
            SizedBox(height: 32, width: double.infinity, child: CustomPaint(painter: SparkPainter(history, color))),
          ],
          if (load != null) ...[
            const SizedBox(height: 8),
            ClipRRect(
              borderRadius: BorderRadius.circular(99),
              child: LinearProgressIndicator(
                value: load,
                minHeight: 7,
                color: load >= .85 ? cs.error : (load >= .6 ? const Color(0xFFF59E0B) : const Color(0xFF16A34A)),
                backgroundColor: cs.surfaceContainerHighest,
              ),
            ),
            const SizedBox(height: 3),
            Text('${(load * 100).round()}% of its ${mbpsText(cap)} Mbit/s in use', style: TextStyle(fontSize: 11.5, color: cs.onSurfaceVariant)),
          ],
          const SizedBox(height: 8),
          if (test != null)
            Wrap(spacing: 10, children: [
              Text('${mbpsText(test['mbps'])} Mbit/s tested${test['approx'] == true ? ' (about)' : ''}',
                  style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 13)),
              if (test['ms'] != null) Text('${test['ms']} ms', style: const TextStyle(fontSize: 13)),
              if (toI(test['loss']) > 0) Text('${test['loss']}% lost', style: const TextStyle(fontSize: 13)),
              Text('${test['ago'] ?? ''}', style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
            ])
          else if (last != null && last['ok'] != true)
            Text('Last test: ${last['note'] ?? ''}', style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
          if (running != null) ...[
            const SizedBox(height: 6),
            Row(children: [
              const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2)),
              const SizedBox(width: 8),
              Text(running['status'] == 'waiting' ? 'Waiting for the router…' : 'Testing this line…',
                  style: TextStyle(fontSize: 12.5, color: cs.primary, fontWeight: FontWeight.w700)),
            ]),
          ],
          if ('${verdict['text'] ?? ''}'.isNotEmpty) ...[
            const SizedBox(height: 8),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(9),
              decoration: BoxDecoration(color: vBg, borderRadius: BorderRadius.circular(10)),
              child: Text('${verdict['text']}', style: TextStyle(fontSize: 12.5, color: vFg, height: 1.3)),
            ),
          ],
          if (onTest != null || (canChooseMain && onMain != null && line['carrying'] != true)) ...[
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 6, children: [
              if (onTest != null)
                OutlinedButton.icon(
                  onPressed: busyTest || line['off'] == true ? null : onTest,
                  icon: const Icon(Icons.speed, size: 18),
                  label: const Text('Test'),
                ),
              if (canChooseMain && onMain != null && line['carrying'] != true)
                verdict['can_main'] == true
                    ? FilledButton.icon(onPressed: busyMain ? null : onMain, icon: mainIcon, label: mainLabel)
                    : FilledButton.tonalIcon(onPressed: busyMain ? null : onMain, icon: mainIcon, label: mainLabel),
            ]),
          ],
        ]),
      ),
    );
  }
}

class _Speed extends StatelessWidget {
  const _Speed({required this.icon, required this.value, required this.color});
  final IconData icon;
  final String value;
  final Color color;
  @override
  Widget build(BuildContext context) => Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
        Padding(padding: const EdgeInsets.only(bottom: 4), child: Icon(icon, size: 16, color: color)),
        const SizedBox(width: 2),
        Text(value, style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w900, height: 1)),
      ]);
}

/// The download over the last minutes: a thin line with a soft fill, scaled to its own peak.
class SparkPainter extends CustomPainter {
  SparkPainter(this.values, this.color);
  final List<double> values;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    if (values.length < 2) return;
    final peak = values.fold<double>(0.5, (a, b) => b > a ? b : a);
    final pts = <Offset>[
      for (var i = 0; i < values.length; i++)
        Offset(i / (values.length - 1) * size.width, size.height - 2 - (values[i] / peak) * (size.height - 4)),
    ];
    final line = Path()..moveTo(pts.first.dx, pts.first.dy);
    for (final p in pts.skip(1)) {
      line.lineTo(p.dx, p.dy);
    }
    final area = Path.from(line)
      ..lineTo(size.width, size.height)
      ..lineTo(0, size.height)
      ..close();
    canvas.drawPath(area, Paint()..color = color.withValues(alpha: .12));
    canvas.drawPath(
        line,
        Paint()
          ..color = color
          ..style = PaintingStyle.stroke
          ..strokeWidth = 2
          ..strokeJoin = StrokeJoin.round
          ..strokeCap = StrokeCap.round);
  }

  @override
  bool shouldRepaint(SparkPainter old) => old.values.length != values.length || old.color != color || !_same(old.values, values);

  static bool _same(List<double> a, List<double> b) {
    if (a.length != b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] != b[i]) return false;
    }
    return true;
  }
}

/// One piece of advice: what is wrong (or right) and the one thing to do.
class AdviceTile extends StatelessWidget {
  const AdviceTile({super.key, required this.item, this.onAction});
  final Map<String, dynamic> item;
  final VoidCallback? onAction;

  static IconData iconFor(String icon) {
    switch (icon) {
      case 'down':
        return Icons.portable_wifi_off;
      case 'swap':
        return Icons.swap_horiz;
      case 'speed':
        return Icons.speed;
      case 'full':
        return Icons.hourglass_bottom;
      case 'loss':
        return Icons.signal_cellular_connected_no_internet_4_bar;
      case 'test':
        return Icons.play_circle_outline;
      case 'clock':
        return Icons.history;
      case 'reach':
        return Icons.cloud_off;
      case 'single':
        return Icons.cable;
      case 'share':
        return Icons.call_split;
      case 'auto':
        return Icons.auto_awesome;
      case 'check':
        return Icons.check_circle_outline;
      default:
        return Icons.info_outline;
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final dark = Theme.of(context).brightness == Brightness.dark;
    final tone = '${item['tone'] ?? 'info'}';
    final Color fg;
    final Color bg;
    switch (tone) {
      case 'bad':
        fg = dark ? const Color(0xFFF6C6C6) : const Color(0xFFB42318);
        bg = dark ? const Color(0xFF321A1E) : const Color(0xFFFFF6F6);
        break;
      case 'warn':
        fg = dark ? const Color(0xFFF3D8A0) : const Color(0xFFB45309);
        bg = dark ? const Color(0xFF2E2410) : const Color(0xFFFFFAF0);
        break;
      case 'good':
        fg = dark ? const Color(0xFFB8ECD0) : const Color(0xFF15803D);
        bg = dark ? const Color(0xFF123024) : const Color(0xFFF3FBF7);
        break;
      default:
        fg = cs.primary;
        bg = cs.surfaceContainerHighest.withValues(alpha: .6);
    }
    final action = (item['action'] as Map?)?.cast<String, dynamic>();
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
      decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(14)),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(iconFor('${item['icon'] ?? ''}'), color: fg, size: 20),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('${item['title'] ?? ''}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 13.5)),
            const SizedBox(height: 2),
            Text('${item['text'] ?? ''}', style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant, height: 1.3)),
            if (action != null && onAction != null) ...[
              const SizedBox(height: 6),
              TextButton(
                style: TextButton.styleFrom(padding: EdgeInsets.zero, visualDensity: VisualDensity.compact),
                onPressed: onAction,
                child: Text('${action['label'] ?? 'Do it'}'),
              ),
            ],
          ]),
        ),
      ]),
    );
  }
}

/// The router tab's small card: each line's speed now. Tap opens the Internet lines screen.
class LinesCard extends StatefulWidget {
  const LinesCard({super.key, required this.routerId, required this.routerName});
  final int routerId;
  final String routerName;
  @override
  State<LinesCard> createState() => _LinesCardState();
}

class _LinesCardState extends State<LinesCard> {
  Map<String, dynamic>? _d;
  Timer? _live;
  bool _failed = false;
  String? _err;

  String get _path => linesPath(widget.routerId);

  @override
  void initState() {
    super.initState();
    _d = Store.I.peek(_path);
    _load();
    _live = Timer.periodic(const Duration(seconds: 8), (_) => _pulse());
  }

  @override
  void dispose() {
    _live?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final d = await Store.I.fetch(_path, timeout: const Duration(seconds: 40), fresh: const Duration(minutes: 2));
      if (mounted) {
        setState(() {
          _d = d;
          _err = null;
        });
      }
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() {
        if (e.status == 403) {
          _failed = true;
        } else if (_d == null) {
          _err = e.message;
        }
      });
    }
  }

  Future<void> _pulse() async {
    if (!mounted || _d == null || _failed) return;
    if (!(ModalRoute.of(context)?.isCurrent ?? true)) return;        // the Internet lines screen is open on top
    try {
      final d = await Api.I.get('${_path}live/', timeout: const Duration(seconds: 12));
      final rates = (d['rates'] as Map?)?.cast<String, dynamic>() ?? const {};
      if (!mounted || _d == null) return;
      setState(() {
        for (final l in asMaps(_d!['lines'])) {
          final r = (rates['${l['interface']}'] as Map?)?.cast<String, dynamic>();
          if (r == null) continue;
          l['rx_mbps'] = toD(r['rx_mbps']);
          l['tx_mbps'] = toD(r['tx_mbps']);
        }
        _d = Map<String, dynamic>.from(_d!);
      });
    } on ApiError catch (_) {}
  }

  Future<void> _open() async {
    await openRouterLines(context, routerId: widget.routerId, routerName: widget.routerName);
    if (mounted) {
      _d = Store.I.peek(_path) ?? _d;
      setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_failed) return const SizedBox.shrink();
    final cs = Theme.of(context).colorScheme;
    final lines = asMaps(_d?['lines']);
    final top = asMaps(_d?['advice']).where((a) => a['tone'] == 'bad' || a['tone'] == 'warn').toList();
    return SectionCard(
      title: 'Internet lines',
      trailing: TextButton(onPressed: _open, child: const Text('Speed & main line')),
      child: InkWell(
        onTap: _open,
        borderRadius: BorderRadius.circular(12),
        child: Column(children: [
          if (_d == null)
            _err == null ? const LinearProgressIndicator() : EmptyNote(_err!)
          else if (lines.isEmpty)
            const EmptyNote('TapTap does not see an internet line on this router yet.')
          else
            for (var i = 0; i < lines.length; i++)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 5),
                child: Row(children: [
                  Container(width: 9, height: 9,
                      decoration: BoxDecoration(color: lines[i]['up'] == true ? const Color(0xFF16A34A) : cs.error, shape: BoxShape.circle)),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text.rich(
                      TextSpan(children: [
                        TextSpan(text: '${lines[i]['label']}', style: const TextStyle(fontWeight: FontWeight.w800)),
                        if (lines[i]['role'] == 'main') TextSpan(text: '  main', style: TextStyle(color: lineColors[i % lineColors.length], fontWeight: FontWeight.w900, fontSize: 12)),
                        if (lines[i]['role'] == 'backup') TextSpan(text: '  backup', style: TextStyle(color: cs.onSurfaceVariant, fontSize: 12)),
                      ]),
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                  Icon(Icons.arrow_downward, size: 14, color: lineColors[i % lineColors.length]),
                  Text(mbpsText(lines[i]['rx_mbps']), style: const TextStyle(fontWeight: FontWeight.w900, fontFeatures: [FontFeature.tabularFigures()])),
                  const SizedBox(width: 8),
                  Icon(Icons.arrow_upward, size: 14, color: cs.onSurfaceVariant),
                  Text(mbpsText(lines[i]['tx_mbps']), style: const TextStyle(fontWeight: FontWeight.w700, fontFeatures: [FontFeature.tabularFigures()])),
                  Text(' Mbit/s', style: TextStyle(fontSize: 11, color: cs.onSurfaceVariant)),
                ]),
              ),
          if (top.isNotEmpty) ...[
            const SizedBox(height: 6),
            Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Icon(top.first['tone'] == 'bad' ? Icons.error_outline : Icons.tips_and_updates_outlined, size: 17,
                  color: top.first['tone'] == 'bad' ? cs.error : const Color(0xFFB45309)),
              const SizedBox(width: 8),
              Expanded(child: Text('${top.first['title']}', style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700))),
            ]),
          ],
        ]),
      ),
    );
  }
}

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:uuid/uuid.dart';

import '../app/api.dart';
import '../app/format.dart';
import '../app/state.dart';
import '../data/store.dart';
import '../data/sync_engine.dart';
import '../widgets/common.dart';

/// Agents and their cash — the website's agent page in the pocket of whoever goes round collecting.
///
///   * who owes what, most first; agents who have not handed anything in for two weeks are flagged
///   * "Your bag today": what YOU collected today, by method — the cash you should have on you tonight
///   * one agent: balance, the batches still to hand in, recent collections and their receipts, call / WhatsApp
///   * collect: type the amount and see where it goes before you confirm (oldest batch first, exactly like the
///     website), hold to confirm, then send the receipt to the agent on WhatsApp
///
/// The phone can never do more than the person may do on the web (server: core/views_mobile_cash.py): seeing agents
/// needs an agent or finance right, collecting needs "Collect cash from agents". A slow line cannot record the same
/// cash twice — every collection carries its own key, and trying again returns the first receipt.
class AgentsScreen extends StatefulWidget {
  const AgentsScreen({super.key});
  @override
  State<AgentsScreen> createState() => _AgentsScreenState();
}

class _AgentsScreenState extends State<AgentsScreen> {
  Map<String, dynamic>? _d;
  String? _err;
  String _filter = 'owing';
  String _q = '';
  StreamSubscription<String>? _saved;

  @override
  void initState() {
    super.initState();
    _d = Store.I.peek(Pages.agents);                   // as the phone kept it: shown at once
    _saved = Store.I.changes.listen((k) {
      if (k != Pages.agents || !mounted) return;
      final d = Store.I.peekKey(k);
      if (d != null) setState(() => _d = d);
    });
    _load();
  }

  @override
  void dispose() {
    _saved?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final d = await Store.I.fetch(Pages.agents);
      if (!mounted) return;
      setState(() {
        _d = d;
        _err = null;
      });
    } on ApiError catch (e) {
      if (mounted) setState(() => _err = e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = _d;
    final cur = '${d?['currency'] ?? context.read<AppState>().currency}';
    final all = asMaps(d?['agents']);
    final q = _q.trim().toLowerCase();
    final rows = all.where((a) {
      if (q.isNotEmpty && !'${a['name']} ${a['phone']} ${a['location']}'.toLowerCase().contains(q)) return false;
      return switch (_filter) {
        'owing' => toD(a['outstanding']) > 0,
        'slow' => a['slow'] == true,
        _ => true,
      };
    }).toList();
    final t = (d?['totals'] as Map?)?.cast<String, dynamic>() ?? const {};
    return Scaffold(
      appBar: AppBar(title: const Text('Agents & cash')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 40), children: [
          if (_err != null && d == null) ErrorCard(message: _err!, onRetry: _load),
          if (d == null && _err == null) ...[const SkeletonCard(height: 150), const SizedBox(height: 12), const SkeletonCard(height: 300)],
          if (d != null) ...[
            if (d['can_collect'] == true) ...[
              BagCard(mine: (d['mine_today'] as Map?)?.cast<String, dynamic>() ?? const {}, currency: cur),
              const SizedBox(height: 12),
            ],
            Row(children: [
              Expanded(child: _Stat(label: 'Still to collect', value: money(toD(t['outstanding']), cur), sub: '${toI(t['owing'])} agents owe')),
              const SizedBox(width: 10),
              Expanded(
                child: _Stat(
                  label: 'Handed in today',
                  value: money(toD(t['today']), cur),
                  sub: '${toI(t['today_count'])} collection${toI(t['today_count']) == 1 ? '' : 's'}',
                ),
              ),
            ]),
            const SizedBox(height: 14),
            TextField(
              decoration: const InputDecoration(prefixIcon: Icon(Icons.search), hintText: 'Find an agent'),
              onChanged: (v) => setState(() => _q = v),
            ),
            const SizedBox(height: 10),
            Wrap(spacing: 8, children: [
              for (final f in const [('owing', 'Owing'), ('slow', 'Not handed in lately'), ('all', 'All')])
                ChoiceChip(
                  label: Text(f.$1 == 'slow' && toI(t['slow']) > 0 ? '${f.$2} · ${toI(t['slow'])}' : f.$2),
                  selected: _filter == f.$1,
                  onSelected: (_) => setState(() => _filter = f.$1),
                ),
            ]),
            const SizedBox(height: 8),
            if (rows.isEmpty)
              EmptyNote(_filter == 'owing' && q.isEmpty ? 'Nobody owes anything right now. 🎉' : 'No agent matches.')
            else
              Card(
                child: Column(children: [
                  for (var i = 0; i < rows.length; i++) ...[
                    if (i > 0) const Divider(height: 1, indent: 72),
                    AgentTile(a: rows[i], currency: cur, onTap: () => openAgent(context, toI(rows[i]['id']), '${rows[i]['name']}')),
                  ],
                ]),
              ),
          ],
        ]),
      ),
    );
  }
}

Future<void> openAgent(BuildContext context, int id, String name) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => AgentScreen(id: id, name: name)));

class _Stat extends StatelessWidget {
  const _Stat({required this.label, required this.value, required this.sub});
  final String label, value, sub;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(label, style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant, fontWeight: FontWeight.w600)),
          const SizedBox(height: 4),
          FittedBox(
            fit: BoxFit.scaleDown,
            alignment: Alignment.centerLeft,
            child: Text(value, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800, letterSpacing: -.4)),
          ),
          Text(sub, style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
        ]),
      ),
    );
  }
}

/// What this person collected today: the cash they should have on them, by method — and a message to send it on.
class BagCard extends StatelessWidget {
  const BagCard({super.key, required this.mine, required this.currency});
  final Map<String, dynamic> mine;
  final String currency;

  String _text(String who) {
    final methods = asMaps(mine['by_method']).map((m) => '${m['label']} ${money(toD(m['amount']), currency)}').join(' · ');
    return '💼 Cash collected today${who.isEmpty ? '' : ' by $who'}: ${money(toD(mine['total']), currency)} '
        'from ${toI(mine['agents'])} agent${toI(mine['agents']) == 1 ? '' : 's'} (${toI(mine['count'])} collections)'
        '${methods.isEmpty ? '' : '\n$methods'}';
  }

  @override
  Widget build(BuildContext context) {
    final app = context.read<AppState>();
    final brand = app.brand;
    final total = toD(mine['total']);
    return Container(
      padding: const EdgeInsets.fromLTRB(18, 16, 12, 16),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(22),
        gradient: LinearGradient(colors: [brand, Color.lerp(brand, const Color(0xFF0B1220), .55)!], begin: Alignment.topLeft, end: Alignment.bottomRight),
      ),
      child: Row(children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            const Row(children: [
              Icon(Icons.account_balance_wallet_outlined, color: Colors.white70, size: 18),
              SizedBox(width: 6),
              Text('Your bag today', style: TextStyle(color: Colors.white70, fontWeight: FontWeight.w700)),
            ]),
            const SizedBox(height: 6),
            Text(money(total, currency), style: const TextStyle(color: Colors.white, fontSize: 30, fontWeight: FontWeight.w900, letterSpacing: -.6)),
            Text(
              total <= 0
                  ? 'Nothing collected yet today'
                  : 'from ${toI(mine['agents'])} agent${toI(mine['agents']) == 1 ? '' : 's'} · ${toI(mine['count'])} collection${toI(mine['count']) == 1 ? '' : 's'}',
              style: const TextStyle(color: Colors.white70),
            ),
            if (asMaps(mine['by_method']).isNotEmpty) ...[
              const SizedBox(height: 8),
              Wrap(spacing: 6, runSpacing: 6, children: [
                for (final m in asMaps(mine['by_method']))
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    decoration: BoxDecoration(color: Colors.white24, borderRadius: BorderRadius.circular(999)),
                    child: Text('${m['label']} ${money(toD(m['amount']), currency)}',
                        style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700, fontSize: 12.5)),
                  ),
              ]),
            ],
          ]),
        ),
        if (total > 0)
          IconButton(
            tooltip: 'Send today’s total',
            color: Colors.white,
            icon: const Icon(Icons.ios_share),
            onPressed: () => launchUrl(Uri.parse('https://wa.me/?text=${Uri.encodeComponent(_text('${app.user['name'] ?? ''}'))}'),
                mode: LaunchMode.externalApplication),
          ),
      ]),
    );
  }
}

/// One agent in the list: what they owe, how much of it they usually hand in (the ring), and when they last did.
class AgentTile extends StatelessWidget {
  const AgentTile({super.key, required this.a, required this.currency, this.onTap});
  final Map<String, dynamic> a;
  final String currency;
  final VoidCallback? onTap;

  static String initials(String name) {
    final p = name.trim().split(RegExp(r'\s+')).where((x) => x.isNotEmpty).toList();
    if (p.isEmpty) return '?';
    return (p[0][0] + (p.length > 1 ? p[1][0] : '')).toUpperCase();
  }

  /// "last hand-in 3 days ago" / "never handed anything in".
  static String lastLine(Map<String, dynamic> a) {
    final days = a['days'];
    if (days == null) return toD(a['owed']) > 0 ? 'never handed anything in' : 'no sales yet';
    final n = toI(days);
    return n == 0 ? 'handed in today' : (n == 1 ? 'last hand-in yesterday' : 'last hand-in $n days ago');
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final owes = toD(a['outstanding']);
    final rate = (toD(a['rate']) / 100).clamp(0.0, 1.0);
    final slow = a['slow'] == true;
    final ringColor = rate >= .9 ? const Color(0xFF16A34A) : (rate >= .6 ? const Color(0xFFF59E0B) : const Color(0xFFDC2626));
    return ListTile(
      onTap: onTap,
      contentPadding: const EdgeInsets.fromLTRB(14, 6, 10, 6),
      leading: SizedBox(
        width: 46,
        height: 46,
        child: Stack(alignment: Alignment.center, children: [
          Positioned.fill(
            child: CircularProgressIndicator(
              value: rate,
              strokeWidth: 3.5,
              color: ringColor,
              backgroundColor: cs.surfaceContainerHighest,
              semanticsLabel: 'Hands in ${toD(a['rate']).round()}% of what they owe',
            ),
          ),
          Text(initials('${a['name']}'), style: const TextStyle(fontWeight: FontWeight.w800)),
        ]),
      ),
      title: Text('${a['name']}${a['active'] == false ? ' (inactive)' : ''}', style: const TextStyle(fontWeight: FontWeight.w700)),
      subtitle: Text(
        [
          lastLine(a),
          if (toI(a['holding']) > 0) '${toI(a['holding'])} vouchers in hand',
        ].join(' · '),
        style: TextStyle(color: slow ? const Color(0xFFDC2626) : cs.onSurfaceVariant, fontSize: 12.5),
      ),
      trailing: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
        Text(owes > 0 ? money(owes, currency) : 'Settled',
            style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15.5, color: owes > 0 ? cs.onSurface : const Color(0xFF16A34A))),
        if (slow) const Text('⏰ follow up', style: TextStyle(fontSize: 11, color: Color(0xFFDC2626), fontWeight: FontWeight.w700)),
      ]),
    );
  }
}

// ─────────────────────────────── one agent ───────────────────────────────

class AgentScreen extends StatefulWidget {
  const AgentScreen({super.key, required this.id, required this.name});
  final int id;
  final String name;
  @override
  State<AgentScreen> createState() => _AgentScreenState();
}

class _AgentScreenState extends State<AgentScreen> {
  Map<String, dynamic>? _d;
  String? _err;
  StreamSubscription<String>? _saved;

  String get _path => Pages.agent(widget.id);

  @override
  void initState() {
    super.initState();
    _d = Store.I.peek(_path);
    _saved = Store.I.changes.listen((k) {
      if (k != _path || !mounted) return;
      final d = Store.I.peekKey(k);
      if (d != null) setState(() => _d = d);
    });
    _load();
  }

  @override
  void dispose() {
    _saved?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final d = await Store.I.fetch(_path);
      if (!mounted) return;
      setState(() {
        _d = d;
        _err = null;
      });
    } on ApiError catch (e) {
      if (mounted) setState(() => _err = e.message);
    }
  }

  Future<void> _collect({Map<String, dynamic>? batch}) async {
    final d = _d;
    if (d == null) return;
    final done = await showCollectSheet(context, agent: d, batch: batch);
    if (done == true) {
      unawaited(_load());
      Store.I.fetch(Pages.agents).ignore();               // the list too (balances, your bag today)
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = _d;
    final cs = Theme.of(context).colorScheme;
    final a = (d?['agent'] as Map?)?.cast<String, dynamic>() ?? {'name': widget.name};
    final cur = '${d?['currency'] ?? context.read<AppState>().currency}';
    final bal = (d?['balance'] as Map?)?.cast<String, dynamic>() ?? const {};
    final owes = toD(bal['outstanding']);
    final owed = toD(bal['owed']);
    final canCollect = d?['can_collect'] == true;
    final phone = '${a['phone'] ?? ''}'.trim();
    return Scaffold(
      appBar: AppBar(title: Text('${a['name']}'), actions: [
        if (phone.isNotEmpty)
          IconButton(
            tooltip: 'Call',
            icon: const Icon(Icons.call_outlined),
            onPressed: () => launchUrl(Uri.parse('tel:${phone.replaceAll(RegExp(r'[^\d+]'), '')}')),
          ),
        if ('${a['whatsapp'] ?? ''}'.isNotEmpty)
          IconButton(
            tooltip: 'WhatsApp',
            icon: const Icon(Icons.chat_outlined),
            onPressed: () => launchUrl(Uri.parse('https://wa.me/${a['whatsapp']}'), mode: LaunchMode.externalApplication),
          ),
      ]),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 120), children: [
          if (_err != null && d == null) ErrorCard(message: _err!, onRetry: _load),
          if (d == null && _err == null) const SkeletonCard(height: 220),
          if (d != null) ...[
            Card(
              child: Padding(
                padding: const EdgeInsets.all(18),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(owes > 0 ? 'Owes' : 'Settled', style: TextStyle(color: cs.onSurfaceVariant, fontWeight: FontWeight.w600)),
                  Text(money(owes, cur),
                      style: TextStyle(fontSize: 34, fontWeight: FontWeight.w900, letterSpacing: -.8, color: owes > 0 ? cs.onSurface : const Color(0xFF16A34A))),
                  const SizedBox(height: 10),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(99),
                    child: LinearProgressIndicator(
                      value: owed > 0 ? (toD(bal['collected']) / owed).clamp(0.0, 1.0) : 1,
                      minHeight: 8,
                      backgroundColor: cs.surfaceContainerHighest,
                    ),
                  ),
                  const SizedBox(height: 6),
                  Text('${money(toD(bal['collected']), cur)} handed in of ${money(owed, cur)} owed in all · ${a['commission'] ?? ''}',
                      style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
                  if (toI(d['holding']) > 0) ...[
                    const SizedBox(height: 4),
                    Text('${toI(d['holding'])} vouchers in hand, worth ${money(toD(d['holding_value']), cur)} when sold',
                        style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
                  ],
                  if ('${a['location'] ?? ''}'.isNotEmpty) ...[
                    const SizedBox(height: 4),
                    Text('📍 ${a['location']}', style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
                  ],
                ]),
              ),
            ),
            const SizedBox(height: 12),
            if (asMaps(d['batches']).isNotEmpty)
              SectionCard(
                title: 'Batches still to hand in',
                child: Column(children: [
                  for (final b in asMaps(d['batches'])) _BatchRow(b: b, currency: cur, onCollect: canCollect && b['can_collect'] == true ? () => _collect(batch: b) : null),
                ]),
              ),
            if (asMaps(d['batches']).isNotEmpty) const SizedBox(height: 12),
            SectionCard(
              title: 'Recent collections',
              child: asMaps(d['collections']).isEmpty
                  ? const EmptyNote('Nothing handed in yet.')
                  : Column(children: [
                      for (final c in asMaps(d['collections']))
                        ListTile(
                          contentPadding: EdgeInsets.zero,
                          leading: const Icon(Icons.receipt_long_outlined),
                          title: Text(money(toD(c['amount']), cur), style: const TextStyle(fontWeight: FontWeight.w800)),
                          subtitle: Text('${fullDate(c['at'])} · ${c['method']}${'${c['by'] ?? ''}'.isEmpty ? '' : ' · ${c['by']}'}',
                              style: const TextStyle(fontSize: 12.5)),
                          trailing: const Icon(Icons.chevron_right),
                          onTap: () => showReceipt(context, toI(c['id'])),
                        ),
                    ]),
            ),
          ],
        ]),
      ),
      floatingActionButton: d != null && canCollect && owes > 0
          ? FloatingActionButton.extended(
              onPressed: () => _collect(),
              icon: const Icon(Icons.payments_outlined),
              label: const Text('Collect cash'),
            )
          : null,
    );
  }
}

class _BatchRow extends StatelessWidget {
  const _BatchRow({required this.b, required this.currency, this.onCollect});
  final Map<String, dynamic> b;
  final String currency;
  final VoidCallback? onCollect;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final due = toD(b['due']);
    final status = '${b['status']}';
    final color = switch (status) {
      'due' => const Color(0xFFDC2626),
      'partial' => const Color(0xFFF59E0B),
      'waiting' => cs.onSurfaceVariant,
      _ => const Color(0xFF16A34A),
    };
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(child: Text('${b['name']}', style: const TextStyle(fontWeight: FontWeight.w700), overflow: TextOverflow.ellipsis)),
          Text(toD(b['remaining']) > 0 ? '${money(toD(b['remaining']), currency)} to hand in' : '${b['label']}',
              style: TextStyle(fontWeight: FontWeight.w800, color: color)),
        ]),
        const SizedBox(height: 2),
        Text(
          '${b['plan'] ?? ''}${'${b['plan'] ?? ''}'.isEmpty ? '' : ' · '}${toI(b['sold'])} of ${toI(b['total'])} sold'
          '${toI(b['left']) > 0 ? ' · ${toI(b['left'])} in hand' : ''} · ${b['label']}',
          style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant),
        ),
        const SizedBox(height: 6),
        Row(children: [
          Expanded(
            child: ClipRRect(
              borderRadius: BorderRadius.circular(99),
              child: LinearProgressIndicator(
                value: due > 0 ? (toD(b['collected']) / due).clamp(0.0, 1.0) : 0,
                minHeight: 6,
                color: color,
                backgroundColor: cs.surfaceContainerHighest,
              ),
            ),
          ),
          if (onCollect != null) ...[
            const SizedBox(width: 10),
            TextButton(onPressed: onCollect, child: const Text('Collect')),
          ],
        ]),
      ]),
    );
  }
}

// ─────────────────────────────── collect ───────────────────────────────

/// An amount as typed: "1,250" / "1250.5" / " D 300 " → a number; anything else → null.
double? parseAmount(String s) {
  final t = s.replaceAll(RegExp(r'[^\d.]'), '');
  if (t.isEmpty || '.'.allMatches(t).length > 1) return null;
  return double.tryParse(t);
}

/// Collect cash from [agent] (the agent page's data), for all they owe or for one [batch]. True when recorded.
Future<bool?> showCollectSheet(BuildContext context, {required Map<String, dynamic> agent, Map<String, dynamic>? batch}) =>
    showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (_) => CollectSheet(agent: agent, batch: batch),
    );

class CollectSheet extends StatefulWidget {
  const CollectSheet({super.key, required this.agent, this.batch});
  final Map<String, dynamic> agent;
  final Map<String, dynamic>? batch;
  @override
  State<CollectSheet> createState() => _CollectSheetState();
}

class _CollectSheetState extends State<CollectSheet> {
  final _amount = TextEditingController();
  final _ref = TextEditingController();
  final _note = TextEditingController();
  String _method = 'cash';
  String _key = const Uuid().v4();                    // the same key on a retry: never recorded twice
  Map<String, dynamic>? _preview;
  Map<String, dynamic>? _receipt;
  String? _err;
  bool _busy = false, _unsure = false;
  Timer? _debounce;

  Map<String, dynamic> get _a => (widget.agent['agent'] as Map?)?.cast<String, dynamic>() ?? const {};
  String get _cur => '${widget.agent['currency'] ?? 'D'}';
  double get _max => widget.batch != null
      ? toD(widget.batch!['remaining'])
      : toD(((widget.agent['balance'] as Map?) ?? const {})['outstanding']);
  double? get _value => parseAmount(_amount.text);

  @override
  void dispose() {
    _debounce?.cancel();
    _amount.dispose();
    _ref.dispose();
    _note.dispose();
    super.dispose();
  }

  void _changed() {
    setState(() {
      _err = null;
      _unsure = false;
    });
    _debounce?.cancel();
    final v = _value;
    if (v == null || v <= 0) {
      setState(() => _preview = null);
      return;
    }
    _debounce = Timer(const Duration(milliseconds: 350), () => _loadPreview(v));
  }

  Future<void> _loadPreview(double v) async {
    try {
      final d = await Api.I.get(Pages.agent(toI(_a['id'])), query: {
        'preview': v.toStringAsFixed(2),
        if (widget.batch != null) 'batch': '${widget.batch!['id']}',
      }, timeout: const Duration(seconds: 10));
      if (!mounted || _value != v) return;
      setState(() => _preview = (d['preview'] as Map?)?.cast<String, dynamic>());
    } catch (_) {
      // no preview on a slow line: TapTap still checks the amount when it is recorded
    }
  }

  void _set(double v) {
    final s = v == v.roundToDouble() ? v.toStringAsFixed(0) : v.toStringAsFixed(2);
    _amount.value = TextEditingValue(text: s, selection: TextSelection.collapsed(offset: s.length));
    _changed();
  }

  Future<void> _record() async {
    final v = _value;
    if (v == null || v <= 0 || _busy) return;
    setState(() {
      _busy = true;
      _err = null;
    });
    try {
      final d = await Api.I.post('/api/mobile/v1/agents/${toI(_a['id'])}/collect/', {
        'amount': v.toStringAsFixed(2),
        'method': _method,
        if (_ref.text.trim().isNotEmpty) 'reference': _ref.text.trim(),
        if (_note.text.trim().isNotEmpty) 'note': _note.text.trim(),
        if (widget.batch != null) 'batch': widget.batch!['id'],
        'key': _key,
      });
      if (!mounted) return;
      HapticFeedback.heavyImpact();
      setState(() {
        _receipt = (d['receipt'] as Map?)?.cast<String, dynamic>();
        _unsure = false;
        _key = const Uuid().v4();
      });
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() {
        _err = e.message;
        _unsure = e.status == 0;                       // it may or may not have reached TapTap: retry is safe
      });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final bottom = MediaQuery.of(context).viewInsets.bottom;
    return Padding(
      padding: EdgeInsets.fromLTRB(18, 0, 18, 18 + bottom),
      child: AnimatedSwitcher(
        duration: const Duration(milliseconds: 280),
        child: _receipt == null
            ? _form(context)
            : ReceiptView(key: const ValueKey('receipt'), r: _receipt!, currency: _cur, onDone: () => Navigator.of(context).pop(true)),
      ),
    );
  }

  Widget _form(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final v = _value;
    final methods = asMaps(widget.agent['methods']);
    final tooMuch = v != null && v > _max + 0.001;
    final p = _preview;
    final quick = <double>{
      _max,
      if (_max >= 200) (_max / 2).roundToDouble(),
      for (final r in const [100.0, 500.0, 1000.0, 5000.0])
        if (r < _max) r,
    }.toList()
      ..sort();
    return SingleChildScrollView(
      key: const ValueKey('form'),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(widget.batch == null ? 'Collect from ${_a['name']}' : '${widget.batch!['name']} · ${_a['name']}',
            style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
        const SizedBox(height: 2),
        Text('${widget.batch == null ? 'Owes' : 'Batch balance'} ${money(_max, _cur)}', style: TextStyle(color: cs.onSurfaceVariant)),
        const SizedBox(height: 14),
        TextField(
          controller: _amount,
          autofocus: true,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[\d.,]'))],
          style: const TextStyle(fontSize: 30, fontWeight: FontWeight.w900),
          decoration: InputDecoration(
            prefixText: '$_cur ',
            prefixStyle: TextStyle(fontSize: 30, fontWeight: FontWeight.w900, color: cs.onSurfaceVariant),
            hintText: '0',
            errorText: tooMuch ? 'More than ${money(_max, _cur)} is owed' : null,
          ),
          onChanged: (_) => _changed(),
        ),
        const SizedBox(height: 10),
        Wrap(spacing: 8, runSpacing: 6, children: [
          for (final q in quick)
            ActionChip(
              label: Text(q == _max ? 'All · ${money(q, _cur)}' : money(q, _cur)),
              onPressed: () => _set(q),
            ),
        ]),
        if (p != null && !tooMuch && asMaps(p['rows']).isNotEmpty) ...[
          const SizedBox(height: 14),
          AllocationPreview(p: p, currency: _cur),
        ],
        const SizedBox(height: 14),
        const Text('Paid by', style: TextStyle(fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        Wrap(spacing: 8, runSpacing: 6, children: [
          for (final m in methods)
            ChoiceChip(
              label: Text('${m['label']}'),
              selected: _method == '${m['key']}',
              onSelected: (_) => setState(() => _method = '${m['key']}'),
            ),
        ]),
        if (_method != 'cash') ...[
          const SizedBox(height: 10),
          TextField(controller: _ref, decoration: const InputDecoration(labelText: 'Reference (transaction id)')),
        ],
        const SizedBox(height: 10),
        TextField(controller: _note, decoration: const InputDecoration(labelText: 'Note (optional)')),
        if (_err != null) ...[
          const SizedBox(height: 12),
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: cs.errorContainer, borderRadius: BorderRadius.circular(14)),
            child: Text(
              _unsure ? '$_err\nIt may already be recorded — hold the button again: it will never be recorded twice.' : _err!,
              style: TextStyle(color: cs.onErrorContainer),
            ),
          ),
        ],
        const SizedBox(height: 16),
        HoldToConfirm(
          label: v == null || v <= 0 ? 'Type the amount' : 'Hold to collect ${money(v, _cur)}',
          busy: _busy,
          enabled: v != null && v > 0 && !tooMuch,
          onConfirmed: _record,
        ),
      ]),
    );
  }
}

/// Where an amount goes before it is collected: batch by batch, oldest first, then the agent's general balance.
class AllocationPreview extends StatelessWidget {
  const AllocationPreview({super.key, required this.p, required this.currency});
  final Map<String, dynamic> p;
  final String currency;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: cs.primaryContainer.withValues(alpha: .45), borderRadius: BorderRadius.circular(16)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Where it goes', style: TextStyle(fontWeight: FontWeight.w800, color: cs.onPrimaryContainer)),
        const SizedBox(height: 6),
        for (final r in asMaps(p['rows']))
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 2),
            child: Row(children: [
              Icon(r['clears'] == true ? Icons.check_circle : Icons.timelapse, size: 16,
                  color: r['clears'] == true ? const Color(0xFF16A34A) : const Color(0xFFF59E0B)),
              const SizedBox(width: 6),
              Expanded(child: Text('${r['batch']}', overflow: TextOverflow.ellipsis)),
              Text(money(toD(r['amount']), currency), style: const TextStyle(fontWeight: FontWeight.w800)),
              const SizedBox(width: 6),
              SizedBox(
                width: 96,
                child: Text(r['clears'] == true ? 'cleared' : '${money(toD(r['after']), currency)} left',
                    textAlign: TextAlign.right, style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
              ),
            ]),
          ),
        if (toD(p['general']) > 0)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 2),
            child: Row(children: [
              const Icon(Icons.account_balance_wallet_outlined, size: 16),
              const SizedBox(width: 6),
              const Expanded(child: Text('General balance')),
              Text(money(toD(p['general']), currency), style: const TextStyle(fontWeight: FontWeight.w800)),
              const SizedBox(width: 102),
            ]),
          ),
        const Divider(height: 14),
        Text('Still owed after this: ${money(toD(p['after']), currency)}', style: const TextStyle(fontWeight: FontWeight.w700)),
      ]),
    );
  }
}

/// A button you hold for a moment: money is never recorded by a stray tap in a pocket or a crowded shop.
class HoldToConfirm extends StatefulWidget {
  const HoldToConfirm({super.key, required this.label, required this.onConfirmed, this.enabled = true, this.busy = false});
  final String label;
  final VoidCallback onConfirmed;
  final bool enabled, busy;
  @override
  State<HoldToConfirm> createState() => _HoldToConfirmState();
}

class _HoldToConfirmState extends State<HoldToConfirm> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 900))
    ..addStatusListener((s) {
      if (s == AnimationStatus.completed) {
        HapticFeedback.mediumImpact();
        widget.onConfirmed();
        _c.value = 0;
      }
    });

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  void _down() {
    if (!widget.enabled || widget.busy) return;
    HapticFeedback.selectionClick();
    _c.forward();
  }

  void _up() {
    if (_c.status != AnimationStatus.completed) _c.reverse();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final on = widget.enabled && !widget.busy;
    return Semantics(
      button: true,
      enabled: on,
      label: widget.label,
      onLongPress: on ? widget.onConfirmed : null,
      child: GestureDetector(
        onTapDown: (_) => _down(),
        onTapUp: (_) => _up(),
        onTapCancel: _up,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(16),
          child: SizedBox(
            height: 56,
            child: Stack(fit: StackFit.expand, children: [
              ColoredBox(color: on ? cs.primary.withValues(alpha: .25) : cs.surfaceContainerHighest),
              AnimatedBuilder(
                animation: _c,
                builder: (_, __) => FractionallySizedBox(
                  alignment: Alignment.centerLeft,
                  widthFactor: _c.value,
                  child: ColoredBox(color: cs.primary),
                ),
              ),
              Center(
                child: widget.busy
                    ? SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5, color: cs.onPrimary))
                    : Row(mainAxisSize: MainAxisSize.min, children: [
                        Icon(Icons.touch_app_outlined, color: on ? cs.onSurface : cs.onSurfaceVariant),
                        const SizedBox(width: 8),
                        Text(widget.label, style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16, color: on ? cs.onSurface : cs.onSurfaceVariant)),
                      ]),
              ),
            ]),
          ),
        ),
      ),
    );
  }
}

// ─────────────────────────────── receipts ───────────────────────────────

/// A collection's receipt again (from the agent page), to read or send on.
Future<void> showReceipt(BuildContext context, int id) async {
  final messenger = ScaffoldMessenger.of(context);
  final cur = context.read<AppState>().currency;
  Map<String, dynamic>? r;
  try {
    final d = await Api.I.get('/api/mobile/v1/collections/$id/');
    r = (d['receipt'] as Map?)?.cast<String, dynamic>();
  } on ApiError catch (e) {
    messenger.showSnackBar(SnackBar(content: Text(e.message)));
    return;
  }
  if (r == null || !context.mounted) return;
  final receipt = r;
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    showDragHandle: true,
    builder: (ctx) => Padding(
      padding: const EdgeInsets.fromLTRB(18, 0, 18, 18),
      child: ReceiptView(r: receipt, currency: cur, fresh: false, onDone: () => Navigator.of(ctx).pop()),
    ),
  );
}

/// The receipt: number, amount (also in words), where it went, balance before → after; send it to the agent.
class ReceiptView extends StatelessWidget {
  const ReceiptView({super.key, required this.r, required this.currency, required this.onDone, this.fresh = true});
  final Map<String, dynamic> r;
  final String currency;
  final VoidCallback onDone;
  final bool fresh;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final agent = (r['agent'] as Map?)?.cast<String, dynamic>() ?? const {};
    final phone = '${agent['phone'] ?? ''}'.replaceAll(RegExp(r'\D'), '');
    final wa = phone.length == 7 ? '220$phone' : phone;      // Gambian local numbers get the country code
    final text = '${r['text'] ?? ''}';
    return SingleChildScrollView(
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        if (fresh)
          TweenAnimationBuilder<double>(
            tween: Tween(begin: .4, end: 1),
            duration: const Duration(milliseconds: 420),
            curve: Curves.elasticOut,
            builder: (_, s, child) => Transform.scale(scale: s, child: child),
            child: const Icon(Icons.check_circle, size: 64, color: Color(0xFF16A34A)),
          ),
        if (fresh) const SizedBox(height: 6),
        Text(fresh ? 'Collected' : 'Receipt', textAlign: TextAlign.center, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
        Text(money(toD(r['amount']), currency),
            textAlign: TextAlign.center, style: const TextStyle(fontSize: 34, fontWeight: FontWeight.w900, letterSpacing: -.8)),
        Text('${r['words'] ?? ''}', textAlign: TextAlign.center, style: TextStyle(color: cs.onSurfaceVariant, fontSize: 12.5)),
        const SizedBox(height: 12),
        Card(
          color: cs.surfaceContainerHighest.withValues(alpha: .5),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              _line('Receipt', '${r['number']}', mono: true),
              _line('From', '${agent['name'] ?? ''}'),
              _line('When', fullDate(r['at'])),
              _line('Paid by', '${r['method_label'] ?? ''}${'${r['reference'] ?? ''}'.isEmpty ? '' : ' · ${r['reference']}'}'),
              if ('${r['by'] ?? ''}'.isNotEmpty) _line('Collected by', '${r['by']}'),
              const Divider(height: 18),
              for (final a in asMaps(r['allocations'])) _line('${a['batch']}', '${money(toD(a['amount']), currency)} · ${a['label']}'),
              if (toD(r['general']) > 0) _line('General balance', money(toD(r['general']), currency)),
              const Divider(height: 18),
              _line('Balance', '${money(toD(r['before']), currency)} → ${money(toD(r['after']), currency)}', bold: true),
            ]),
          ),
        ),
        const SizedBox(height: 14),
        FilledButton.icon(
          icon: const Icon(Icons.send),
          label: Text(wa.isEmpty ? 'Send the receipt' : 'Send to ${agent['name']} on WhatsApp'),
          onPressed: () => launchUrl(Uri.parse('https://wa.me/${wa.isEmpty ? '' : wa}?text=${Uri.encodeComponent(text)}'),
              mode: LaunchMode.externalApplication),
        ),
        const SizedBox(height: 8),
        Row(children: [
          Expanded(
            child: OutlinedButton.icon(
              icon: const Icon(Icons.copy, size: 18),
              label: const Text('Copy'),
              onPressed: () {
                Clipboard.setData(ClipboardData(text: text));
                ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Receipt copied')));
              },
            ),
          ),
          const SizedBox(width: 8),
          Expanded(child: FilledButton.tonal(onPressed: onDone, child: const Text('Done'))),
        ]),
      ]),
    );
  }

  static Widget _line(String k, String v, {bool mono = false, bool bold = false}) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 3),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SizedBox(width: 110, child: Text(k, style: const TextStyle(fontSize: 13, color: Colors.grey))),
          Expanded(
            child: Text(v,
                style: TextStyle(
                    fontSize: 13.5,
                    fontWeight: bold ? FontWeight.w800 : FontWeight.w600,
                    fontFeatures: mono ? const [FontFeature.tabularFigures()] : null)),
          ),
        ]),
      );
}

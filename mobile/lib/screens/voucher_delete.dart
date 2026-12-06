import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../app/api.dart';
import '../app/format.dart';
import '../app/state.dart';
import '../widgets/common.dart';

/// Deleting vouchers and batches — the website's recycle bin, on the phone (server: core/views_mobile_bin.py).
///
/// The same rules as the website, decided by TapTap: only unused vouchers go (used ones are history and stay), a
/// reason is required, a sale on a deleted voucher leaves finance, the codes come off their routers and are never
/// issued again, and nothing in the bin comes back. Before anything happens the sheet shows exactly what will:
/// how many go, which stay and why, the money taken out of finance, and how each router is told.
/// A big delete (20 or more, or one with sales) is confirmed by holding the button (HoldToConfirm), so a stray tap
/// does nothing.

const _quick = ['Printed by mistake', 'Damaged cards', 'Wrong plan', 'Test vouchers', 'Duplicate'];

/// Delete these vouchers (the selection of a list). Resolves to TapTap's answer, or null when nothing was deleted.
Future<Map<String, dynamic>?> deleteVouchers(BuildContext context, List<int> ids) => _sheet(
      context,
      preview: () => Api.I.get('/api/mobile/v1/vouchers/delete/', query: {'ids': ids.join(',')}),
      send: (reason) => Api.I.post('/api/mobile/v1/vouchers/delete/', {'ids': ids, 'reason': reason}, const Duration(seconds: 90)),
      title: (n) => n == 1 ? 'Delete 1 voucher?' : 'Delete $n vouchers?',
    );

/// Delete a whole batch: its unused vouchers go; used ones keep the batch in your batches.
Future<Map<String, dynamic>?> deleteBatch(BuildContext context, int id, String name) => _sheet(
      context,
      preview: () => Api.I.get('/api/mobile/v1/batches/$id/delete/'),
      send: (reason) => Api.I.post('/api/mobile/v1/batches/$id/delete/', {'reason': reason}, const Duration(seconds: 90)),
      title: (n) => 'Delete batch $name?',
    );

Future<Map<String, dynamic>?> _sheet(BuildContext context,
    {required Future<Map<String, dynamic>> Function() preview,
    required Future<Map<String, dynamic>> Function(String reason) send,
    required String Function(int n) title}) async {
  final out = await showModalBottomSheet<Map<String, dynamic>>(
    context: context,
    isScrollControlled: true,
    showDragHandle: true,
    builder: (_) => _DeleteSheet(preview: preview, send: send, title: title),
  );
  if (out != null && context.mounted) showDeleteResult(context, out);
  return out;
}

/// TapTap's answer as a message; the router notes and kept vouchers one tap away.
///
/// The message outlives the screen that asked for it: a voucher or batch screen closes right after its delete, and
/// the message stays on the app's own messenger for 6 s. So "Details" opens from the app's navigator, never from that
/// screen — opening it from a screen that was already gone closed the app (1.13.0).
void showDeleteResult(BuildContext context, Map<String, dynamic> d) {
  final notes = ((d['notes'] as List?) ?? const []).map((e) => '$e').where((e) => e.isNotEmpty).toList();
  final messenger = ScaffoldMessenger.maybeOf(context);
  if (messenger == null) return;
  messenger.showSnackBar(SnackBar(
    content: Text('${d['message'] ?? 'Moved to the bin.'}'),
    behavior: SnackBarBehavior.floating,
    backgroundColor: d['warning'] == true ? const Color(0xFFB45309) : null,
    duration: const Duration(seconds: 6),
    action: notes.isEmpty
        ? null
        : SnackBarAction(
            label: 'Details',
            onPressed: () {
              final nav = navigatorKey.currentState;
              if (nav == null || !nav.mounted) return;
              showDialog<void>(
                context: nav.context,
                builder: (c) => AlertDialog(
                  title: const Text('What happened'),
                  content: SingleChildScrollView(
                    child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
                      for (final n in notes) Padding(padding: const EdgeInsets.only(bottom: 8), child: Text('• $n')),
                    ]),
                  ),
                  actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('OK'))],
                ),
              );
            },
          ),
  ));
}

class _DeleteSheet extends StatefulWidget {
  const _DeleteSheet({required this.preview, required this.send, required this.title});
  final Future<Map<String, dynamic>> Function() preview;
  final Future<Map<String, dynamic>> Function(String reason) send;
  final String Function(int n) title;
  @override
  State<_DeleteSheet> createState() => _DeleteSheetState();
}

class _DeleteSheetState extends State<_DeleteSheet> {
  final _reason = TextEditingController();
  Map<String, dynamic>? _d;
  String? _err;
  bool _sending = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _reason.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() {
      _err = null;
      _d = null;
    });
    try {
      final d = await widget.preview();
      if (mounted) setState(() => _d = d);
    } on ApiError catch (e) {
      if (mounted) setState(() => _err = e.message);
    }
  }

  Future<void> _go() async {
    final reason = _reason.text.trim();
    if (reason.isEmpty || _sending) return;
    setState(() {
      _sending = true;
      _err = null;
    });
    HapticFeedback.mediumImpact();
    try {
      final d = await widget.send(reason);
      if (mounted) Navigator.of(context).pop(d);
    } on ApiError catch (e) {
      if (mounted) {
        setState(() {
          _sending = false;
          _err = e.message;
        });
      }
    }
  }

  Map<String, dynamic> get _p => ((_d?['preview'] as Map?) ?? const {}).cast<String, dynamic>();

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final n = toI(_p['delete']);
    final can = _d?['can'] == true;
    final big = n >= 20 || toI(_p['sold']) > 0;
    return Padding(
      padding: EdgeInsets.fromLTRB(20, 0, 20, MediaQuery.of(context).viewInsets.bottom + 20),
      child: SingleChildScrollView(
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(_d == null ? 'Delete' : widget.title(n), style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w800)),
          const SizedBox(height: 10),
          if (_d == null && _err == null)
            const Padding(padding: EdgeInsets.all(24), child: Center(child: CircularProgressIndicator(strokeWidth: 2.5))),
          if (_err != null) ...[
            ErrorCard(message: _err!, onRetry: _d == null ? _load : null),
            const SizedBox(height: 8),
          ],
          if (_d != null) ...[
            for (final l in asMaps(_d!['lines'])) _Line(line: l),
            if (!can) ...[
              const SizedBox(height: 8),
              Text('${_d!['why_not'] ?? ''}'.isNotEmpty ? '${_d!['why_not']}' : 'Nothing here can be deleted.',
                  style: TextStyle(fontWeight: FontWeight.w700, color: cs.onSurfaceVariant)),
              const SizedBox(height: 12),
              OutlinedButton(onPressed: () => Navigator.pop(context), child: const Text('Close')),
            ],
            if (can) ...[
              const SizedBox(height: 12),
              TextField(
                controller: _reason,
                maxLength: 255,
                enabled: !_sending,
                textCapitalization: TextCapitalization.sentences,
                onChanged: (_) => setState(() {}),
                decoration: const InputDecoration(hintText: 'Why? (kept with the record in the bin)'),
              ),
              Wrap(spacing: 8, runSpacing: 4, children: [
                for (final q in _quick)
                  ActionChip(label: Text(q), onPressed: _sending ? null : () => setState(() => _reason.text = q)),
              ]),
              const SizedBox(height: 14),
              if (big)
                HoldToConfirm(                             // widgets/common.dart — the cash screen's button, in red
                  label: _reason.text.trim().isEmpty ? 'Give a reason first' : 'Hold to move $n to the bin',
                  enabled: _reason.text.trim().isNotEmpty,
                  busy: _sending,
                  color: cs.error,
                  onConfirmed: _go,
                )
              else if (_sending)
                const Padding(padding: EdgeInsets.all(10), child: Center(child: CircularProgressIndicator(strokeWidth: 2.5)))
              else
                FilledButton.icon(
                  style: FilledButton.styleFrom(backgroundColor: cs.error, minimumSize: const Size.fromHeight(48)),
                  onPressed: _reason.text.trim().isEmpty ? null : _go,
                  icon: const Icon(Icons.delete_outline),
                  label: Text(n == 1 ? 'Move to the bin' : 'Move $n to the bin'),
                ),
              TextButton(onPressed: _sending ? null : () => Navigator.pop(context), child: const Text('Keep them')),
            ],
          ],
        ]),
      ),
    );
  }
}

/// One line of "what will happen", with its icon and tone.
class _Line extends StatelessWidget {
  const _Line({required this.line});
  final Map<String, dynamic> line;

  static const _icons = <String, IconData>{
    'delete': Icons.delete_outline,
    'lock': Icons.lock_outline,
    'money': Icons.payments_outlined,
    'agent': Icons.storefront_outlined,
    'router': Icons.router_outlined,
    'batch': Icons.inventory_2_outlined,
    'info': Icons.info_outline,
  };

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tone = '${line['tone'] ?? 'info'}';
    final icon = '${line['icon'] ?? 'info'}';
    final color = icon == 'delete'
        ? cs.error
        : switch (tone) {
            'warn' => const Color(0xFFB45309),
            'good' => const Color(0xFF16A34A),
            'mute' => cs.onSurfaceVariant,
            _ => cs.primary,
          };
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(_icons[icon] ?? Icons.info_outline, size: 20, color: color),
        const SizedBox(width: 10),
        Expanded(
          child: Text('${line['text'] ?? ''}',
              style: TextStyle(fontSize: 14, fontWeight: icon == 'delete' ? FontWeight.w800 : FontWeight.w500,
                  color: tone == 'mute' ? cs.onSurfaceVariant : null)),
        ),
      ]),
    );
  }
}

/// The bin: everything deleted, who deleted it, when and why — and whether each code is off its router yet.
/// Read-only, as on the website.
class BinScreen extends StatefulWidget {
  const BinScreen({super.key});
  @override
  State<BinScreen> createState() => _BinScreenState();
}

class _BinScreenState extends State<BinScreen> {
  String _tab = 'vouchers';
  final _q = TextEditingController();
  List<Map<String, dynamic>> _rows = [];
  Map<String, dynamic> _counts = {};
  int _pending = 0, _page = 1, _seq = 0;
  bool _more = false, _loading = false, _loaded = false;
  String? _err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _q.dispose();
    super.dispose();
  }

  Future<void> _load({bool next = false}) async {
    final page = next ? _page + 1 : 1;
    final seq = ++_seq;
    setState(() => _loading = true);
    try {
      final d = await Api.I.get('/api/mobile/v1/bin/', query: {
        'tab': _tab,
        if (_q.text.trim().isNotEmpty) 'q': _q.text.trim(),
        'page': '$page',
      });
      if (!mounted || seq != _seq) return;
      setState(() {
        final rows = asMaps(d['rows']);
        _rows = page == 1 ? rows : [..._rows, ...rows];
        _page = page;
        _more = d['more'] == true;
        _counts = ((d['counts'] as Map?) ?? const {}).cast<String, dynamic>();
        _pending = toI(d['pending']);
        _err = null;
        _loading = false;
        _loaded = true;
      });
    } on ApiError catch (e) {
      if (!mounted || seq != _seq) return;
      setState(() {
        _err = e.message;
        _loading = false;
        _loaded = true;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final cur = context.read<AppState>().currency;
    return Scaffold(
      appBar: AppBar(title: const Text('Bin')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 40),
          children: [
            Text('What was deleted, by whom and why. Nothing here comes back or is deleted again — its codes are never issued again.',
                style: TextStyle(color: cs.onSurfaceVariant, fontSize: 13)),
            const SizedBox(height: 12),
            SegmentedButton<String>(
              segments: [
                ButtonSegment(value: 'vouchers', label: Text('Vouchers · ${_counts['vouchers'] ?? '…'}')),
                ButtonSegment(value: 'batches', label: Text('Batches · ${_counts['batches'] ?? '…'}')),
              ],
              selected: {_tab},
              onSelectionChanged: (s) {
                setState(() {
                  _tab = s.first;
                  _rows = [];
                  _loaded = false;
                });
                _load();
              },
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _q,
              textInputAction: TextInputAction.search,
              onSubmitted: (_) => _load(),
              decoration: InputDecoration(
                hintText: _tab == 'vouchers' ? 'Code, plan, batch or reason' : 'Batch name or reason',
                prefixIcon: const Icon(Icons.search),
              ),
            ),
            if (_pending > 0 && _tab == 'vouchers') ...[
              const SizedBox(height: 10),
              InfoCard(
                icon: Icons.router_outlined,
                title: 'Coming off the routers',
                text: '$_pending deleted code${_pending == 1 ? ' is' : 's are'} still to come off ${_pending == 1 ? 'its router' : 'their routers'} '
                    '— TapTap keeps trying until the router confirms.',
              ),
            ],
            const SizedBox(height: 10),
            if (_err != null) ErrorCard(message: _err!, onRetry: _load),
            if (!_loaded && _err == null) ...[
              for (var i = 0; i < 4; i++) ...[const SkeletonCard(height: 74), const SizedBox(height: 10)],
            ],
            if (_loaded && _err == null && _rows.isEmpty) const EmptyNote('The bin is empty.'),
            for (final r in _rows) ...[
              _tab == 'vouchers' ? _BinVoucher(r: r, currency: cur) : _BinBatch(r: r, currency: cur),
              const SizedBox(height: 8),
            ],
            if (_more)
              Center(
                child: _loading
                    ? const Padding(padding: EdgeInsets.all(12), child: CircularProgressIndicator(strokeWidth: 2.5))
                    : TextButton(onPressed: () => _load(next: true), child: const Text('Show more')),
              ),
          ],
        ),
      ),
    );
  }
}

class _BinVoucher extends StatelessWidget {
  const _BinVoucher({required this.r, required this.currency});
  final Map<String, dynamic> r;
  final String currency;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final removal = '${r['removal'] ?? ''}';
    final (IconData icon, Color color) = switch (removal) {
      'removed' => (Icons.check_circle, const Color(0xFF16A34A)),
      'queued' => (Icons.schedule, cs.primary),
      'failed' => (Icons.error_outline, const Color(0xFFB45309)),
      _ => (Icons.remove_circle_outline, cs.onSurfaceVariant),
    };
    final sale = r['sale'];
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 14, 12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(
              child: Text('${r['code']}',
                  style: const TextStyle(fontFamily: 'monospace', fontWeight: FontWeight.w900, fontSize: 16, letterSpacing: 1)),
            ),
            Tooltip(message: '${r['removal_text'] ?? ''}', child: Icon(icon, size: 20, color: color)),
          ]),
          const SizedBox(height: 2),
          Text('${r['plan']} · ${money(toD(r['price']), currency)}${'${r['batch'] ?? ''}'.isEmpty ? '' : ' · ${r['batch']}'}',
              style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13)),
          Text('“${r['reason']}” — ${r['by']}, ${ago(r['deleted_at'])}',
              style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
          if (sale != null)
            Text('Sale of ${money(toD(sale), currency)} taken out of finance',
                style: const TextStyle(fontSize: 12.5, color: Color(0xFFB45309), fontWeight: FontWeight.w600)),
          Text('${r['removal_text'] ?? ''}', style: TextStyle(fontSize: 12, color: color)),
        ]),
      ),
    );
  }
}

class _BinBatch extends StatelessWidget {
  const _BinBatch({required this.r, required this.currency});
  final Map<String, dynamic> r;
  final String currency;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final sales = toD(r['sales_amount']);
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 14, 12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('${r['name']}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15.5)),
          const SizedBox(height: 2),
          Text(
              [
                if ('${r['plan'] ?? ''}'.isNotEmpty) '${r['plan']}',
                '${toI(r['vouchers'])} voucher${toI(r['vouchers']) == 1 ? '' : 's'} deleted',
                if ('${r['holder'] ?? 'Shop'}' != 'Shop') '${r['holder']}',
              ].join(' · '),
              style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13)),
          Text('“${r['reason']}” — ${r['by']}, ${ago(r['deleted_at'])}', style: TextStyle(fontSize: 12.5, color: cs.onSurfaceVariant)),
          if (sales > 0)
            Text('${money(sales, currency)} of sales taken out of finance',
                style: const TextStyle(fontSize: 12.5, color: Color(0xFFB45309), fontWeight: FontWeight.w600)),
        ]),
      ),
    );
  }
}

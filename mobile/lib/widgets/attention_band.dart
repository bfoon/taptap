import 'package:flutter/material.dart';

/// A band at the top of Today for what needs you now — a router that is down, a router selling less than usual —
/// with what to check (server: core/views_mobile_lines.py attention()). Tap opens the router.
class AttentionBand extends StatefulWidget {
  const AttentionBand({super.key, required this.item, this.onOpen});
  final Map<String, dynamic> item;
  final VoidCallback? onOpen;
  @override
  State<AttentionBand> createState() => _AttentionBandState();
}

class _AttentionBandState extends State<AttentionBand> {
  bool _open = false;

  static IconData iconFor(String kind) {
    switch (kind) {
      case 'router_down':
        return Icons.portable_wifi_off;
      case 'router_restart':
        return Icons.restart_alt;
      case 'sales_drop':
        return Icons.trending_down;
      default:
        return Icons.info_outline;
    }
  }

  @override
  Widget build(BuildContext context) {
    final a = widget.item;
    final dark = Theme.of(context).brightness == Brightness.dark;
    final level = '${a['level'] ?? 'info'}';
    final Color bg;
    final Color fg;
    if (level == 'danger') {
      bg = dark ? const Color(0xFF3A1D22) : const Color(0xFFFDECEC);
      fg = dark ? const Color(0xFFFFD6D6) : const Color(0xFF9B1C1C);
    } else if (level == 'warning') {
      bg = dark ? const Color(0xFF3A2C10) : const Color(0xFFFFF4E0);
      fg = dark ? const Color(0xFFF7D9A0) : const Color(0xFF7A4B00);
    } else {
      bg = dark ? const Color(0xFF15283F) : const Color(0xFFE8F1FE);
      fg = dark ? const Color(0xFFCFE2FF) : const Color(0xFF1E4E8C);
    }
    final advice = (a['advice'] as List? ?? const []).map((e) => '$e').where((e) => e.trim().isNotEmpty).toList();
    return Semantics(
      container: true,
      label: '${a['title']}',
      child: Material(
        color: bg,
        borderRadius: BorderRadius.circular(18),
        child: InkWell(
          borderRadius: BorderRadius.circular(18),
          onTap: widget.onOpen,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(14, 12, 6, 12),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Padding(padding: const EdgeInsets.only(top: 2), child: Icon(iconFor('${a['kind']}'), color: fg, size: 22)),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('${a['title'] ?? ''}', style: TextStyle(color: fg, fontWeight: FontWeight.w900, fontSize: 15)),
                    const SizedBox(height: 2),
                    Text('${a['text'] ?? ''}', style: TextStyle(color: fg, fontSize: 12.5, height: 1.3)),
                    if (!_open && advice.isNotEmpty) ...[
                      const SizedBox(height: 4),
                      Text('→ ${advice.first}',
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(color: fg, fontSize: 12, fontStyle: FontStyle.italic)),
                    ],
                  ]),
                ),
                if (advice.length > 1 || (advice.length == 1 && advice.first.length > 70))
                  IconButton(
                    tooltip: _open ? 'Hide' : 'What to check',
                    visualDensity: VisualDensity.compact,
                    onPressed: () => setState(() => _open = !_open),
                    icon: Icon(_open ? Icons.expand_less : Icons.expand_more, color: fg),
                  )
                else if (widget.onOpen != null)
                  Padding(padding: const EdgeInsets.only(top: 2, right: 6), child: Icon(Icons.chevron_right, color: fg)),
              ]),
              if (_open)
                Padding(
                  padding: const EdgeInsets.only(left: 32, top: 8, right: 10),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('What to check', style: TextStyle(color: fg, fontWeight: FontWeight.w800, fontSize: 12.5)),
                    const SizedBox(height: 4),
                    for (final t in advice)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 4),
                        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                          Text('•  ', style: TextStyle(color: fg, fontWeight: FontWeight.w900)),
                          Expanded(child: Text(t, style: TextStyle(color: fg, fontSize: 12.5, height: 1.3))),
                        ]),
                      ),
                  ]),
                ),
            ]),
          ),
        ),
      ),
    );
  }
}

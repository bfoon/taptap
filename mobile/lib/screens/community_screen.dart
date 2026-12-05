import 'dart:io';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../app/api.dart';
import '../app/format.dart';
import '../widgets/common.dart';

/// TapTap Community: owners, agents, resellers and the TapTap team ask, share and help each other
/// (core/views_mobile_community.py — the same rules as the website's /community/).
const String _base = '/api/mobile/v1/community/';
const List<String> _defaultEmojis = ['👍', '❤️', '🎉', '😂', '🙏', '💡'];

Future<void> openCommunity(BuildContext context) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => const CommunityScreen()));

Future<void> openCommunityPost(BuildContext context, int id) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => CommunityPostScreen(id: id)));

Map<String, dynamic> _m(dynamic v) => v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};

List<Map<String, dynamic>> _l(dynamic v) =>
    v is List ? v.whereType<Map>().map((e) => e.cast<String, dynamic>()).toList() : <Map<String, dynamic>>[];

void _toast(BuildContext context, String m, {bool error = false}) {
  ScaffoldMessenger.of(context).showSnackBar(SnackBar(
    content: Text(m),
    behavior: SnackBarBehavior.floating,
    duration: Duration(seconds: error ? 6 : 3),
    backgroundColor: error ? Theme.of(context).colorScheme.error : null,
  ));
}

Widget _avatar(Map<String, dynamic> a, {double radius = 18}) {
  return Stack(clipBehavior: Clip.none, children: [
    Avatar(text: '${a['initials'] ?? '?'}', radius: radius, color: hexColor(a['color'] as String?)),
    Positioned(right: -4, bottom: -4, child: Text('${a['level_emoji'] ?? ''}', style: TextStyle(fontSize: radius * .62))),
  ]);
}

Widget _who(BuildContext context, Map<String, dynamic> a, String sub) {
  final cs = Theme.of(context).colorScheme;
  final badges = (a['badges'] as List? ?? const []).map((e) => '$e').toList();
  return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    Wrap(crossAxisAlignment: WrapCrossAlignment.center, spacing: 4, runSpacing: 2, children: [
      Text('${a['name'] ?? 'Someone'}', style: const TextStyle(fontWeight: FontWeight.w800)),
      for (final b in badges.take(2))
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
          decoration: BoxDecoration(
            color: b == 'TapTap team' ? const Color(0xFF1769E0) : cs.surfaceContainerHighest,
            borderRadius: BorderRadius.circular(99),
          ),
          child: Text(b, style: TextStyle(fontSize: 10, fontWeight: FontWeight.w800, color: b == 'TapTap team' ? Colors.white : cs.onSurfaceVariant)),
        ),
    ]),
    if (sub.isNotEmpty) Text(sub, style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
  ]);
}

String _sub(Map<String, dynamic> x) {
  final parts = <String>[];
  if ('${x['role'] ?? ''}'.isNotEmpty) parts.add('${x['role']}');
  if ('${x['business'] ?? ''}'.isNotEmpty) parts.add('${x['business']}');
  final when = ago(x['at']);
  if (when.isNotEmpty) parts.add(when);
  if (x['edited'] == true) parts.add('edited');
  return parts.join(' · ');
}

Future<void> _report(BuildContext context, String path, {int? reply}) async {
  const reasons = [
    ['spam', 'Spam or selling in the wrong place'],
    ['rude', 'Rude or hurtful'],
    ['scam', 'Looks like a scam'],
    ['wrong', 'Wrong or dangerous advice'],
    ['other', 'Something else'],
  ];
  final reason = await showDialog<String>(
    context: context,
    builder: (c) => SimpleDialog(
      title: const Text('Report to the TapTap team'),
      children: [
        for (final r in reasons) SimpleDialogOption(onPressed: () => Navigator.pop(c, r[0]), child: Text(r[1])),
      ],
    ),
  );
  if (reason == null || !context.mounted) return;
  try {
    await Api.I.post(path, {'action': 'report', 'reason': reason, if (reply != null) 'reply': reply});
    if (context.mounted) _toast(context, 'Thank you — the TapTap team will look at it');
  } on ApiError catch (e) {
    if (context.mounted) _toast(context, e.message, error: true);
  }
}

// ═══════════════════════════ the feed ═══════════════════════════

class CommunityScreen extends StatefulWidget {
  const CommunityScreen({super.key});
  @override
  State<CommunityScreen> createState() => _CommunityScreenState();
}

class _CommunityScreenState extends State<CommunityScreen> {
  static const _tabs = [
    ['hot', 'For you'],
    ['new', 'New'],
    ['unanswered', 'Unanswered'],
    ['ideas', 'Ideas'],
    ['following', 'Following'],
    ['mine', 'Mine'],
  ];
  String _tab = 'hot';
  String _space = '';
  final List<Map<String, dynamic>> _posts = [];
  List<Map<String, dynamic>> _spaces = [];
  List<Map<String, dynamic>> _kinds = [];
  List<String> _emojis = _defaultEmojis;
  Map<String, dynamic> _me = {};
  int _unread = 0;
  int _page = 1;
  bool _more = false;
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load({bool next = false}) async {
    if (!next) {
      setState(() {
        _loading = true;
        _error = null;
      });
    }
    try {
      final d = await Api.I.get(_base, query: {
        'tab': _tab,
        if (_space.isNotEmpty) 'space': _space,
        'page': '${next ? _page + 1 : 1}',
      });
      if (!mounted) return;
      setState(() {
        if (!next) _posts.clear();
        _posts.addAll(_l(d['posts']));
        _page = toI(d['page']);
        _more = d['more'] == true;
        _spaces = _l(d['spaces']);
        _kinds = _l(d['kinds']);
        final em = d['emojis'];
        if (em is List && em.isNotEmpty) _emojis = em.map((e) => '$e').toList();
        _me = _m(d['me']);
        _unread = toI(d['unread']);
        _loading = false;
      });
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.message;
        _loading = false;
      });
    }
  }

  Future<void> _compose() async {
    final id = await showModalBottomSheet<int>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (_) => ComposeSheet(spaces: _spaces, kinds: _kinds, space: _space),
    );
    if (id == null || !mounted) return;
    await openCommunityPost(context, id);
    if (mounted) _load();
  }

  Future<void> _open(int id) async {
    await openCommunityPost(context, id);
    if (mounted) _load();
  }

  Widget _meCard() {
    if (_me.isEmpty) return const SizedBox.shrink();
    final cs = Theme.of(context).colorScheme;
    final pct = toI(_me['pct']).clamp(0, 100) / 100.0;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Text('${_me['level_emoji'] ?? '🌱'}', style: const TextStyle(fontSize: 26)),
            const SizedBox(width: 10),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${_me['level']} · ${_me['points']} points', style: const TextStyle(fontWeight: FontWeight.w800)),
                Text(
                  '${_me['next'] ?? ''}'.isEmpty ? 'Top level — thank you for helping!' : '${_me['to_next']} more to ${_me['next']}',
                  style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant),
                ),
              ]),
            ),
            Text('${_me['posts']} · ${_me['replies']} · ${_me['solved']}✅', style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
          ]),
          const SizedBox(height: 8),
          ClipRRect(borderRadius: BorderRadius.circular(99), child: LinearProgressIndicator(value: pct, minHeight: 6)),
        ]),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('Community'),
        actions: [
          IconButton(
            tooltip: 'Notifications',
            onPressed: () async {
              await Navigator.of(context).push(MaterialPageRoute(builder: (_) => const CommunityNoticesScreen()));
              if (mounted) _load();
            },
            icon: Badge(isLabelVisible: _unread > 0, label: Text('$_unread'), child: const Icon(Icons.notifications_outlined)),
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(onPressed: _compose, icon: const Icon(Icons.edit), label: const Text('Post')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 4, 12, 110), children: [
          _meCard(),
          SizedBox(
            height: 46,
            child: ListView(scrollDirection: Axis.horizontal, children: [
              for (final t in _tabs)
                Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: ChoiceChip(
                    label: Text(t[1]),
                    selected: _tab == t[0],
                    onSelected: (_) {
                      setState(() => _tab = t[0]);
                      _load();
                    },
                  ),
                ),
            ]),
          ),
          SizedBox(
            height: 42,
            child: ListView(scrollDirection: Axis.horizontal, children: [
              Padding(
                padding: const EdgeInsets.only(right: 6),
                child: FilterChip(
                  label: const Text('🌍 All'),
                  selected: _space.isEmpty,
                  onSelected: (_) {
                    setState(() => _space = '');
                    _load();
                  },
                ),
              ),
              for (final s in _spaces)
                Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: FilterChip(
                    label: Text('${s['emoji']} ${s['name']}'),
                    selected: _space == '${s['slug']}',
                    onSelected: (_) {
                      setState(() => _space = _space == '${s['slug']}' ? '' : '${s['slug']}');
                      _load();
                    },
                  ),
                ),
            ]),
          ),
          const SizedBox(height: 6),
          if (_error != null) ErrorCard(message: _error!, onRetry: _load),
          if (_loading && _posts.isEmpty) ...[
            const SkeletonCard(height: 150),
            const SizedBox(height: 10),
            const SkeletonCard(height: 150),
          ],
          if (!_loading && _error == null && _posts.isEmpty)
            const Padding(
              padding: EdgeInsets.all(24),
              child: Center(child: Text('Nothing here yet — be the first to post!')),
            ),
          for (final p in _posts)
            PostCard(key: ValueKey('p${p['id']}'), post: p, emojis: _emojis, onOpen: () => _open(toI(p['id']))),
          if (_more)
            Center(
              child: TextButton(onPressed: () => _load(next: true), child: const Text('More posts')),
            ),
        ]),
      ),
    );
  }
}

// ═══════════════════════════ one post ═══════════════════════════

class PostCard extends StatefulWidget {
  const PostCard({super.key, required this.post, required this.emojis, this.full = false, this.onOpen});
  final Map<String, dynamic> post;
  final List<String> emojis;
  final bool full;
  final VoidCallback? onOpen;
  @override
  State<PostCard> createState() => _PostCardState();
}

class _PostCardState extends State<PostCard> {
  late Map<String, dynamic> p = Map<String, dynamic>.from(widget.post);

  @override
  void didUpdateWidget(covariant PostCard old) {
    super.didUpdateWidget(old);
    if (!identical(old.post, widget.post)) p = Map<String, dynamic>.from(widget.post);
  }

  String get _path => '$_base${p['id']}/';

  Future<Map<String, dynamic>?> _act(Map<String, dynamic> body) async {
    try {
      return await Api.I.post(_path, body);
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
      return null;
    }
  }

  Future<void> _react(String e) async {
    final d = await _act({'action': 'react', 'emoji': e});
    if (d == null || !mounted) return;
    setState(() {
      p['reactions'] = _m(d['reactions']);
      p['mine'] = '${d['mine'] ?? ''}';
      p['votes'] = toI(_m(d['reactions'])['👍']);
    });
  }

  Future<void> _vote(int i) async {
    final d = await _act({'action': 'vote', 'option': i});
    if (d == null || !mounted) return;
    setState(() => p['poll'] = _m(d['poll']));
  }

  Future<void> _follow() async {
    final on = p['following'] != true;
    final d = await _act({'action': on ? 'follow' : 'unfollow'});
    if (d == null || !mounted) return;
    setState(() => p['following'] = on);
    _toast(context, on ? 'Following — you will hear about new replies' : 'Not following any more');
  }

  Widget _chip(String text, Color bg, Color fg, {IconData? icon}) => Container(
        margin: const EdgeInsets.only(top: 8),
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(99)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) Icon(icon, size: 14, color: fg),
          if (icon != null) const SizedBox(width: 4),
          Text(text, style: TextStyle(color: fg, fontWeight: FontWeight.w800, fontSize: 12)),
        ]),
      );

  Widget _poll() {
    final poll = _m(p['poll']);
    final rows = _l(poll['rows']);
    final voted = poll['voted'] == true || poll['closed'] == true;
    final cs = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        for (final o in rows)
          Padding(
            padding: const EdgeInsets.only(bottom: 6),
            child: InkWell(
              borderRadius: BorderRadius.circular(12),
              onTap: voted ? null : () => _vote(toI(o['i'])),
              child: Container(
                decoration: BoxDecoration(
                  border: Border.all(color: o['mine'] == true ? cs.primary : cs.outlineVariant),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Stack(children: [
                  if (voted)
                    Positioned.fill(
                      child: FractionallySizedBox(
                        alignment: Alignment.centerLeft,
                        widthFactor: (toI(o['pct']) / 100).clamp(0.0, 1.0).toDouble(),
                        child: Container(
                          decoration: BoxDecoration(color: cs.primaryContainer, borderRadius: BorderRadius.circular(11)),
                        ),
                      ),
                    ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                    child: Row(children: [
                      Expanded(
                        child: Text('${o['text']}${o['mine'] == true ? ' ✓' : ''}',
                            style: TextStyle(fontWeight: o['mine'] == true ? FontWeight.w800 : FontWeight.w500)),
                      ),
                      if (voted) Text('${o['pct']}%', style: const TextStyle(fontWeight: FontWeight.w800)),
                    ]),
                  ),
                ]),
              ),
            ),
          ),
        Text(
          '${poll['total']} vote${toI(poll['total']) == 1 ? '' : 's'}${poll['closed'] == true ? ' · closed' : (voted ? '' : ' · vote to see the results')}',
          style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant),
        ),
      ]),
    );
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final a = _m(p['author']);
    final space = _m(p['space']);
    final images = (p['images'] as List? ?? const []).map((e) => '$e').toList();
    final reactions = _m(p['reactions']).entries.toList()..sort((x, y) => toI(y.value).compareTo(toI(x.value)));
    final mine = '${p['mine'] ?? ''}';
    final spaceColor = hexColor(space['color'] as String?);
    final idea = p['kind'] == 'idea';
    return Card(
      shape: p['pinned'] == true
          ? RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: BorderSide(color: cs.primary, width: 1.2))
          : null,
      child: InkWell(
        borderRadius: BorderRadius.circular(16),
        onTap: widget.onOpen,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 12, 14, 6),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              _avatar(a),
              const SizedBox(width: 10),
              Expanded(child: _who(context, a, _sub(p))),
              if (p['pinned'] == true) Icon(Icons.push_pin, size: 16, color: cs.primary),
              if (p['is_new'] == true)
                Container(
                  margin: const EdgeInsets.only(left: 4),
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
                  decoration: BoxDecoration(color: const Color(0xFFFF6A3D), borderRadius: BorderRadius.circular(99)),
                  child: const Text('New', style: TextStyle(color: Colors.white, fontSize: 10, fontWeight: FontWeight.w900)),
                ),
            ]),
            const SizedBox(height: 8),
            Row(children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                decoration: BoxDecoration(color: spaceColor.withValues(alpha: .12), borderRadius: BorderRadius.circular(99)),
                child: Text('${space['emoji']} ${space['name']}', style: TextStyle(fontSize: 12, color: spaceColor, fontWeight: FontWeight.w700)),
              ),
              const SizedBox(width: 8),
              Text('${p['kind_label']}'.toUpperCase(),
                  style: TextStyle(fontSize: 11, fontWeight: FontWeight.w800, color: cs.onSurfaceVariant, letterSpacing: .4)),
            ]),
            if ('${p['title'] ?? ''}'.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text('${p['title']}', style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w800, height: 1.25)),
              ),
            if ('${p['body'] ?? ''}'.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: widget.full
                    ? SelectableText('${p['body']}', style: const TextStyle(fontSize: 15, height: 1.45))
                    : Text('${p['body']}', maxLines: 6, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 15, height: 1.45)),
              ),
            if (images.isNotEmpty)
              for (final img in (widget.full ? images : images.take(1)))
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(14),
                    child: Image.network(
                      Api.I.imageUrl(img),
                      headers: Api.I.headers,
                      fit: BoxFit.cover,
                      width: double.infinity,
                      height: widget.full ? null : 200,
                      errorBuilder: (_, __, ___) => const SizedBox(height: 40, child: Center(child: Icon(Icons.broken_image_outlined))),
                    ),
                  ),
                ),
            if (!widget.full && images.length > 1)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text('+${images.length - 1} more photo${images.length > 2 ? 's' : ''}', style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
              ),
            if (p['poll'] != null) _poll(),
            if (p['kind'] == 'question' && p['solved'] == true)
              _chip('Solved', const Color(0xFFE4F7EE), const Color(0xFF11824F), icon: Icons.check_circle)
            else if (p['kind'] == 'question' && toI(p['replies']) == 0)
              _chip('No answer yet — can you help?', const Color(0xFFFFF4DC), const Color(0xFF8A5A00), icon: Icons.pan_tool_alt_outlined),
            if (idea && '${p['idea_status'] ?? ''}'.isNotEmpty)
              _chip('${p['idea_status']}', const Color(0xFFF3ECFF), const Color(0xFF6B2FD1), icon: Icons.auto_awesome),
            const Divider(height: 18),
            Row(children: [
              if (idea)
                OutlinedButton.icon(
                  onPressed: () => _react('👍'),
                  style: OutlinedButton.styleFrom(
                    visualDensity: VisualDensity.compact,
                    backgroundColor: mine == '👍' ? const Color(0xFF6B2FD1) : null,
                    foregroundColor: mine == '👍' ? Colors.white : const Color(0xFF6B2FD1),
                  ),
                  icon: const Icon(Icons.arrow_drop_up),
                  label: Text('${toI(p['votes'])} vote${toI(p['votes']) == 1 ? '' : 's'}'),
                )
              else ...[
                Expanded(
                  child: Wrap(spacing: 4, runSpacing: 4, children: [
                    for (final r in reactions)
                      InkWell(
                        borderRadius: BorderRadius.circular(99),
                        onTap: () => _react(r.key),
                        child: Container(
                          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                          decoration: BoxDecoration(
                            border: Border.all(color: r.key == mine ? cs.primary : cs.outlineVariant),
                            color: r.key == mine ? cs.primaryContainer : null,
                            borderRadius: BorderRadius.circular(99),
                          ),
                          child: Text('${r.key} ${r.value}', style: const TextStyle(fontSize: 13)),
                        ),
                      ),
                    PopupMenuButton<String>(
                      tooltip: 'React',
                      onSelected: _react,
                      itemBuilder: (_) => [
                        for (final e in widget.emojis) PopupMenuItem<String>(value: e, child: Text(e, style: const TextStyle(fontSize: 22))),
                      ],
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                        child: Icon(Icons.add_reaction_outlined, size: 20, color: cs.onSurfaceVariant),
                      ),
                    ),
                  ]),
                ),
              ],
              if (idea) const Spacer(),
              TextButton.icon(
                onPressed: widget.onOpen,
                style: TextButton.styleFrom(visualDensity: VisualDensity.compact),
                icon: const Icon(Icons.chat_bubble_outline, size: 18),
                label: Text(toI(p['replies']) == 0 ? 'Reply' : '${p['replies']}'),
              ),
              IconButton(
                tooltip: p['following'] == true ? 'Following' : 'Follow',
                visualDensity: VisualDensity.compact,
                onPressed: _follow,
                icon: Icon(p['following'] == true ? Icons.bookmark : Icons.bookmark_border,
                    color: p['following'] == true ? cs.primary : cs.onSurfaceVariant),
              ),
            ]),
          ]),
        ),
      ),
    );
  }
}

class CommunityPostScreen extends StatefulWidget {
  const CommunityPostScreen({super.key, required this.id});
  final int id;
  @override
  State<CommunityPostScreen> createState() => _CommunityPostScreenState();
}

class _CommunityPostScreenState extends State<CommunityPostScreen> {
  Map<String, dynamic>? _post;
  List<Map<String, dynamic>> _replies = [];
  Map<String, dynamic> _can = {};
  List<String> _emojis = _defaultEmojis;
  String? _error;
  bool _sending = false;
  Map<String, dynamic>? _to;
  File? _photo;
  final _text = TextEditingController();
  final _scroll = ScrollController();

  String get _path => '$_base${widget.id}/';

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _text.dispose();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final d = await Api.I.get(_path);
      if (!mounted) return;
      setState(() {
        _post = _m(d['post']);
        _replies = _l(d['replies']);
        _can = _m(d['can']);
        final em = d['emojis'];
        if (em is List && em.isNotEmpty) _emojis = em.map((e) => '$e').toList();
        _error = null;
      });
    } on ApiError catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<Map<String, dynamic>?> _act(Map<String, dynamic> body) async {
    try {
      return await Api.I.post(_path, body);
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
      return null;
    }
  }

  Future<void> _send() async {
    final body = _text.text.trim();
    if (body.isEmpty && _photo == null) return;
    setState(() => _sending = true);
    try {
      if (_photo != null) {
        await Api.I.upload(_path, {'action': 'reply', 'body': body, 'parent': '${_to?['id'] ?? ''}'}, _photo!, field: 'photo');
      } else {
        await Api.I.post(_path, {'action': 'reply', 'body': body, if (_to != null) 'parent': _to!['id']});
      }
      _text.clear();
      setState(() {
        _to = null;
        _photo = null;
      });
      await _load();
      await Future.delayed(const Duration(milliseconds: 100));
      if (_scroll.hasClients) _scroll.animateTo(_scroll.position.maxScrollExtent, duration: const Duration(milliseconds: 300), curve: Curves.easeOut);
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _pick() async {
    final x = await ImagePicker().pickImage(source: ImageSource.gallery, maxWidth: 1600, imageQuality: 82);
    if (x != null && mounted) setState(() => _photo = File(x.path));
  }

  Future<void> _reactReply(Map<String, dynamic> r, String e) async {
    final d = await _act({'action': 'react', 'emoji': e, 'reply': r['id']});
    if (d == null || !mounted) return;
    setState(() {
      r['reactions'] = _m(d['reactions']);
      r['mine'] = '${d['mine'] ?? ''}';
    });
  }

  Future<void> _answer(Map<String, dynamic> r) async {
    final d = await _act({'action': 'answer', 'reply': r['id']});
    if (d == null || !mounted) return;
    _toast(context, d['answer'] != null ? '✅ Marked as the answer — thank you!' : 'Answer mark removed');
    _load();
  }

  Future<void> _delete({Map<String, dynamic>? r}) async {
    final yes = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(r == null ? 'Delete this post?' : 'Delete this reply?'),
        content: const Text('It is removed for everyone.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Keep')),
          FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Delete')),
        ],
      ),
    );
    if (yes != true) return;
    final d = await _act({'action': 'delete', if (r != null) 'reply': r['id']});
    if (d == null || !mounted) return;
    if (r == null) {
      Navigator.of(context).pop();
    } else {
      _load();
    }
  }

  Future<void> _edit() async {
    final p = _post!;
    final title = TextEditingController(text: '${p['title'] ?? ''}');
    final body = TextEditingController(text: '${p['body'] ?? ''}');
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Edit your post'),
        content: SingleChildScrollView(
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(controller: title, maxLength: 140, decoration: const InputDecoration(labelText: 'Title')),
            TextField(controller: body, maxLines: 6, minLines: 3, decoration: const InputDecoration(labelText: 'Text')),
          ]),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Save')),
        ],
      ),
    );
    if (ok == true) {
      final d = await _act({'action': 'edit', 'title': title.text, 'body': body.text});
      if (d != null) _load();
    }
    title.dispose();
    body.dispose();
  }

  Widget _replyTile(Map<String, dynamic> r) {
    final cs = Theme.of(context).colorScheme;
    final a = _m(r['author']);
    final parent = _m(r['parent']);
    final reactions = _m(r['reactions']).entries.toList()..sort((x, y) => toI(y.value).compareTo(toI(x.value)));
    final mine = '${r['mine'] ?? ''}';
    final isAnswer = r['answer'] == true;
    final postAuthor = toI(_m(_post?['author'])['id']);
    final images = (r['images'] as List? ?? const []).map((e) => '$e').toList();
    final own = toI(a['id']) == toI(_can['me']);
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: isAnswer ? const Color(0xFFE4F7EE).withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .15 : 1) : cs.surfaceContainerLow,
        border: Border.all(color: isAnswer ? const Color(0xFF7CCBA2) : cs.outlineVariant.withValues(alpha: .5)),
        borderRadius: BorderRadius.circular(16),
      ),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        _avatar(a, radius: 15),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Expanded(child: _who(context, a, _sub(r))),
              PopupMenuButton<String>(
                tooltip: 'More',
                padding: EdgeInsets.zero,
                onSelected: (v) {
                  if (v == 'delete') _delete(r: r);
                  if (v == 'report') _report(context, _path, reply: toI(r['id']));
                },
                itemBuilder: (_) => [
                  if (own) const PopupMenuItem(value: 'delete', child: Text('Delete')),
                  if (!own) const PopupMenuItem(value: 'report', child: Text('Report')),
                ],
              ),
            ]),
            if (parent.isNotEmpty)
              Container(
                margin: const EdgeInsets.only(top: 6),
                padding: const EdgeInsets.fromLTRB(8, 4, 8, 4),
                decoration: BoxDecoration(
                  border: Border(left: BorderSide(color: cs.outlineVariant, width: 3)),
                  color: cs.surfaceContainerHighest.withValues(alpha: .5),
                ),
                child: Text('${parent['name']}: ${parent['text']}', maxLines: 2, overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
              ),
            if ('${r['body'] ?? ''}'.isNotEmpty)
              Padding(padding: const EdgeInsets.only(top: 6), child: SelectableText('${r['body']}', style: const TextStyle(height: 1.4))),
            for (final img in images)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(12),
                  child: Image.network(Api.I.imageUrl(img), headers: Api.I.headers, fit: BoxFit.cover,
                      errorBuilder: (_, __, ___) => const Icon(Icons.broken_image_outlined)),
                ),
              ),
            const SizedBox(height: 6),
            Wrap(crossAxisAlignment: WrapCrossAlignment.center, spacing: 4, runSpacing: 4, children: [
              if (isAnswer)
                const Text('✅ Solved it', style: TextStyle(color: Color(0xFF11824F), fontWeight: FontWeight.w800, fontSize: 12)),
              for (final x in reactions)
                InkWell(
                  borderRadius: BorderRadius.circular(99),
                  onTap: () => _reactReply(r, x.key),
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                    decoration: BoxDecoration(
                      border: Border.all(color: x.key == mine ? cs.primary : cs.outlineVariant),
                      color: x.key == mine ? cs.primaryContainer : null,
                      borderRadius: BorderRadius.circular(99),
                    ),
                    child: Text('${x.key} ${x.value}', style: const TextStyle(fontSize: 12)),
                  ),
                ),
              PopupMenuButton<String>(
                tooltip: 'React',
                onSelected: (e) => _reactReply(r, e),
                itemBuilder: (_) => [
                  for (final e in _emojis) PopupMenuItem<String>(value: e, child: Text(e, style: const TextStyle(fontSize: 22))),
                ],
                child: Padding(
                  padding: const EdgeInsets.all(2),
                  child: Icon(Icons.add_reaction_outlined, size: 18, color: cs.onSurfaceVariant),
                ),
              ),
              if (_can['reply'] == true)
                TextButton(
                  style: TextButton.styleFrom(visualDensity: VisualDensity.compact),
                  onPressed: () => setState(() => _to = r),
                  child: const Text('Reply'),
                ),
              if (_can['answer'] == true && toI(a['id']) != postAuthor)
                TextButton.icon(
                  style: TextButton.styleFrom(visualDensity: VisualDensity.compact),
                  onPressed: () => _answer(r),
                  icon: Icon(isAnswer ? Icons.undo : Icons.check_circle_outline, size: 18),
                  label: Text(isAnswer ? 'Undo answer' : 'This solved it'),
                ),
            ]),
          ]),
        ),
      ]),
    );
  }

  Widget _composer() {
    final cs = Theme.of(context).colorScheme;
    return SafeArea(
      top: false,
      child: Container(
        padding: const EdgeInsets.fromLTRB(10, 6, 10, 8),
        decoration: BoxDecoration(color: Theme.of(context).cardColor, border: Border(top: BorderSide(color: cs.outlineVariant))),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          if (_to != null)
            Row(children: [
              Expanded(child: Text('Replying to ${_m(_to!['author'])['name']}', style: TextStyle(fontSize: 12, color: cs.primary))),
              IconButton(visualDensity: VisualDensity.compact, onPressed: () => setState(() => _to = null), icon: const Icon(Icons.close, size: 18)),
            ]),
          if (_photo != null)
            Row(children: [
              ClipRRect(borderRadius: BorderRadius.circular(8), child: Image.file(_photo!, width: 48, height: 48, fit: BoxFit.cover)),
              IconButton(onPressed: () => setState(() => _photo = null), icon: const Icon(Icons.close, size: 18)),
            ]),
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            IconButton(tooltip: 'Add a photo', onPressed: _sending ? null : _pick, icon: const Icon(Icons.image_outlined)),
            Expanded(
              child: TextField(
                controller: _text,
                minLines: 1,
                maxLines: 5,
                maxLength: 4000,
                textCapitalization: TextCapitalization.sentences,
                decoration: InputDecoration(
                  hintText: _post?['kind'] == 'question' && _post?['solved'] != true ? 'Know the answer? Share it' : 'Write a reply',
                  counterText: '',
                  isDense: true,
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(20)),
                ),
              ),
            ),
            const SizedBox(width: 6),
            IconButton.filled(
              onPressed: _sending ? null : _send,
              icon: _sending
                  ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
                  : const Icon(Icons.send),
            ),
          ]),
        ]),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final p = _post;
    final space = _m(p?['space']);
    final answer = _replies.where((r) => r['answer'] == true).toList();
    return Scaffold(
      appBar: AppBar(
        title: Text(p == null ? 'Community' : '${space['emoji']} ${space['name']}'),
        actions: [
          if (p != null)
            PopupMenuButton<String>(
              onSelected: (v) {
                if (v == 'edit') _edit();
                if (v == 'delete') _delete();
                if (v == 'report') _report(context, _path);
              },
              itemBuilder: (_) => [
                if (_can['edit'] == true) const PopupMenuItem(value: 'edit', child: Text('Edit')),
                if (_can['edit'] == true) const PopupMenuItem(value: 'delete', child: Text('Delete')),
                if (toI(_m(p['author'])['id']) != toI(_can['me'])) const PopupMenuItem(value: 'report', child: Text('Report')),
              ],
            ),
        ],
      ),
      body: Column(children: [
        Expanded(
          child: RefreshIndicator(
            onRefresh: _load,
            child: ListView(controller: _scroll, padding: const EdgeInsets.fromLTRB(12, 8, 12, 24), children: [
              if (_error != null) ErrorCard(message: _error!, onRetry: _load),
              if (p == null && _error == null) const SkeletonCard(height: 220),
              if (p != null) PostCard(key: ValueKey('full${p['id']}'), post: p, emojis: _emojis, full: true),
              if (answer.isNotEmpty)
                Card(
                  color: const Color(0xFFE4F7EE).withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .15 : 1),
                  child: ListTile(
                    leading: const Icon(Icons.check_circle, color: Color(0xFF11824F)),
                    title: const Text('The answer', style: TextStyle(fontWeight: FontWeight.w800, color: Color(0xFF11824F))),
                    subtitle: Text('${answer.first['body']}\n— ${_m(answer.first['author'])['name']}', maxLines: 6, overflow: TextOverflow.ellipsis),
                  ),
                ),
              if (p != null)
                Padding(
                  padding: const EdgeInsets.fromLTRB(4, 12, 4, 8),
                  child: Text(
                    _replies.isEmpty
                        ? (p['kind'] == 'question' ? 'No answer yet — you might be the one who knows!' : 'Be the first to reply.')
                        : '${_replies.length} repl${_replies.length == 1 ? 'y' : 'ies'}',
                    style: const TextStyle(fontWeight: FontWeight.w800),
                  ),
                ),
              for (final r in _replies) _replyTile(r),
            ]),
          ),
        ),
        if (p != null && _can['reply'] == true) _composer(),
      ]),
    );
  }
}

// ═══════════════════════════ writing a post ═══════════════════════════

class ComposeSheet extends StatefulWidget {
  const ComposeSheet({super.key, required this.spaces, required this.kinds, this.space = ''});
  final List<Map<String, dynamic>> spaces;
  final List<Map<String, dynamic>> kinds;
  final String space;
  @override
  State<ComposeSheet> createState() => _ComposeSheetState();
}

class _ComposeSheetState extends State<ComposeSheet> {
  static const _icons = {'post': '💬', 'question': '❓', 'tip': '💡', 'poll': '📊', 'idea': '✨', 'win': '🎉', 'announce': '📣'};
  static const _hints = {
    'post': 'Title (optional)',
    'question': 'Your question in one line',
    'tip': 'Your tip in one line',
    'poll': 'The poll question',
    'idea': 'Your idea for TapTap in one line',
    'win': 'What happened? (optional)',
    'announce': 'News title',
  };
  String _kind = 'post';
  late String _space;
  final _title = TextEditingController();
  final _body = TextEditingController();
  final List<TextEditingController> _opts = [TextEditingController(), TextEditingController()];
  File? _photo;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    final allowed = widget.spaces.where((s) => s['staff_only'] != true || widget.kinds.any((k) => k['kind'] == 'announce')).toList();
    _space = widget.space.isNotEmpty && allowed.any((s) => s['slug'] == widget.space)
        ? widget.space
        : (allowed.any((s) => s['slug'] == 'general') ? 'general' : (allowed.isEmpty ? '' : '${allowed.first['slug']}'));
  }

  @override
  void dispose() {
    _title.dispose();
    _body.dispose();
    for (final c in _opts) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _post() async {
    final options = _opts.map((c) => c.text.trim()).where((t) => t.isNotEmpty).toList();
    if (_kind == 'poll' && options.length < 2) {
      _toast(context, 'A poll needs at least 2 choices', error: true);
      return;
    }
    setState(() => _busy = true);
    try {
      final Map<String, dynamic> d;
      if (_photo != null) {
        d = await Api.I.upload(_base, {
          'space': _space,
          'kind': _kind,
          'title': _title.text.trim(),
          'body': _body.text.trim(),
          'options': options.join('\n'),
        }, _photo!, field: 'photo');
      } else {
        d = await Api.I.post(_base, {
          'space': _space,
          'kind': _kind,
          'title': _title.text.trim(),
          'body': _body.text.trim(),
          'options': options,
        });
      }
      if (mounted) Navigator.of(context).pop(toI(d['id']));
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _pick() async {
    final x = await ImagePicker().pickImage(source: ImageSource.gallery, maxWidth: 1600, imageQuality: 82);
    if (x != null && mounted) setState(() => _photo = File(x.path));
  }

  @override
  Widget build(BuildContext context) {
    final staff = widget.kinds.any((k) => k['kind'] == 'announce');
    final spaces = widget.spaces.where((s) => s['staff_only'] != true || staff).toList();
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
          Row(children: [
            const Expanded(child: Text('Share with the community', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800))),
            IconButton(onPressed: () => Navigator.pop(context), icon: const Icon(Icons.close)),
          ]),
          Wrap(spacing: 6, runSpacing: 6, children: [
            for (final k in widget.kinds)
              ChoiceChip(
                label: Text('${_icons['${k['kind']}'] ?? '💬'} ${k['label']}'),
                selected: _kind == k['kind'],
                onSelected: (_) => setState(() {
                  _kind = '${k['kind']}';
                  if (_kind == 'idea' && spaces.any((s) => s['slug'] == 'ideas')) _space = 'ideas';
                  if (_kind == 'announce' && spaces.any((s) => s['slug'] == 'news')) _space = 'news';
                }),
              ),
          ]),
          const SizedBox(height: 12),
          DropdownButtonFormField<String>(
            value: spaces.any((s) => s['slug'] == _space) ? _space : null,
            decoration: const InputDecoration(labelText: 'Space', border: OutlineInputBorder(), isDense: true),
            items: [
              for (final s in spaces) DropdownMenuItem(value: '${s['slug']}', child: Text('${s['emoji']} ${s['name']}')),
            ],
            onChanged: (v) => setState(() => _space = v ?? _space),
          ),
          const SizedBox(height: 10),
          TextField(
            controller: _title,
            maxLength: 140,
            textCapitalization: TextCapitalization.sentences,
            decoration: InputDecoration(labelText: _hints[_kind] ?? 'Title', border: const OutlineInputBorder(), isDense: true),
          ),
          TextField(
            controller: _body,
            minLines: 4,
            maxLines: 10,
            maxLength: 6000,
            textCapitalization: TextCapitalization.sentences,
            decoration: const InputDecoration(labelText: 'Write it here', alignLabelWithHint: true, border: OutlineInputBorder()),
          ),
          if (_kind == 'poll') ...[
            const SizedBox(height: 6),
            for (var i = 0; i < _opts.length; i++)
              Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: TextField(
                  controller: _opts[i],
                  maxLength: 80,
                  decoration: InputDecoration(labelText: 'Choice ${i + 1}', counterText: '', border: const OutlineInputBorder(), isDense: true),
                ),
              ),
            if (_opts.length < 6)
              TextButton.icon(
                onPressed: () => setState(() => _opts.add(TextEditingController())),
                icon: const Icon(Icons.add),
                label: const Text('Add a choice'),
              ),
          ],
          Row(children: [
            TextButton.icon(onPressed: _busy ? null : _pick, icon: const Icon(Icons.image_outlined), label: Text(_photo == null ? 'Photo' : 'Change photo')),
            if (_photo != null)
              ClipRRect(borderRadius: BorderRadius.circular(8), child: Image.file(_photo!, width: 44, height: 44, fit: BoxFit.cover)),
            const Spacer(),
            FilledButton(
              onPressed: _busy || _space.isEmpty ? null : _post,
              child: _busy
                  ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
                  : const Text('Post'),
            ),
          ]),
        ]),
      ),
    );
  }
}

// ═══════════════════════════ notifications ═══════════════════════════

class CommunityNoticesScreen extends StatefulWidget {
  const CommunityNoticesScreen({super.key});
  @override
  State<CommunityNoticesScreen> createState() => _CommunityNoticesScreenState();
}

class _CommunityNoticesScreenState extends State<CommunityNoticesScreen> {
  List<Map<String, dynamic>> _rows = [];
  int _unread = 0;
  bool _loading = true;
  String? _error;

  static const _icons = {
    'reply': '💬',
    'mention': '📍',
    'answer': '✅',
    'react': '❤️',
    'idea': '💡',
    'follow': '🔖',
    'mod': '🛡️',
    'announce': '📣',
  };

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final d = await Api.I.get('${_base}notices/');
      if (!mounted) return;
      setState(() {
        _rows = _l(d['rows']);
        _unread = toI(d['unread']);
        _loading = false;
        _error = null;
      });
    } on ApiError catch (e) {
      if (mounted) {
        setState(() {
          _error = e.message;
          _loading = false;
        });
      }
    }
  }

  Future<void> _readAll() async {
    try {
      await Api.I.post('${_base}notices/');
      _load();
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(
        title: const Text('Community notifications'),
        actions: [if (_unread > 0) TextButton(onPressed: _readAll, child: const Text('All read'))],
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(8, 8, 8, 40), children: [
          if (_error != null) ErrorCard(message: _error!, onRetry: _load),
          if (_loading) const SkeletonCard(height: 120),
          if (!_loading && _rows.isEmpty && _error == null)
            const Padding(
              padding: EdgeInsets.all(24),
              child: Text('Nothing yet. Replies to you, mentions and answers show up here — and as a notification.'),
            ),
          for (final n in _rows)
            ListTile(
              tileColor: n['read'] == true ? null : cs.primaryContainer.withValues(alpha: .35),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
              leading: n['actor'] == null
                  ? CircleAvatar(child: Text(_icons['${n['kind']}'] ?? '📣'))
                  : _avatar(_m(n['actor'])),
              title: Text('${_icons['${n['kind']}'] ?? ''} ${n['text']}'),
              subtitle: Text(ago(n['at'])),
              onTap: n['post'] == null
                  ? null
                  : () async {
                      await openCommunityPost(context, toI(n['post']));
                      if (mounted) _load();
                    },
            ),
        ]),
      ),
    );
  }
}

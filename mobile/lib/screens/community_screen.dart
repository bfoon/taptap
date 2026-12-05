import 'dart:async';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../app/api.dart';
import '../app/format.dart';
import '../app/state.dart';
import '../data/store.dart';
import '../data/sync_engine.dart';
import '../widgets/common.dart';

/// TapTap Community: owners, agents, resellers and the TapTap team ask, share and help each other
/// (core/views_mobile_community.py — the same rules as the website's /community/).
///
/// On the phone: double-tap a post to ❤️ it, hold it for every reaction, swipe a reply to the right to answer it,
/// type @ to mention someone, up to 4 photos (camera or gallery) that open full screen with pinch-to-zoom, links that
/// open (community links open in the app), a draft that waits for you, "Add today's sales" on a win, questions
/// already asked shown while you type yours, "Ask Fit" on a question nobody answered yet, profiles with levels and
/// a little celebration when you reach the next level. The feed is kept on the phone: it shows at once, also offline.
const String _base = Pages.community;
const List<String> _defaultEmojis = ['👍', '❤️', '🎉', '😂', '🙏', '💡'];
const List<String> _levels = ['Newcomer', 'Regular', 'Helper', 'Expert', 'Legend'];

/// Set by the shell: opens the Fit tab with a question ("Ask Fit" on an unanswered community question).
void Function(String question)? communityAskFit;

Future<void> openCommunity(BuildContext context) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => const CommunityScreen()));

Future<void> openCommunityPost(BuildContext context, int id) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => CommunityPostScreen(id: id)));

Future<void> openCommunityMember(BuildContext context, int id) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => CommunityMemberScreen(id: id)));

/// "Ask the community" from anywhere in the app (a router screen, Today): the writing sheet, filled in.
Future<void> askCommunity(BuildContext context,
    {String kind = 'question', String space = 'routers', String title = '', String body = ''}) async {
  Map<String, dynamic>? d = Store.I.peek(_base, _feedQuery('hot', '', ''));
  try {
    d ??= await Api.I.get(_base, query: {'tab': 'new', 'page': '1'});
  } on ApiError catch (e) {
    if (context.mounted) _toast(context, e.message, error: true);
    return;
  }
  if (!context.mounted) return;
  final id = await showModalBottomSheet<int>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (_) => ComposeSheet(
      spaces: asMaps(d?['spaces']),
      kinds: asMaps(d?['kinds']),
      space: space,
      kind: kind,
      title: title,
      body: body,
    ),
  );
  if (id != null && context.mounted) await openCommunityPost(context, id);
}

Map<String, String> _feedQuery(String tab, String space, String q, [int page = 1]) => {
      'tab': tab,
      if (space.isNotEmpty) 'space': space,
      if (q.isNotEmpty) 'q': q,
      'page': '$page',
    };

Map<String, dynamic> _m(dynamic v) => v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};

void _toast(BuildContext context, String m, {bool error = false}) {
  ScaffoldMessenger.of(context).showSnackBar(SnackBar(
    content: Text(m),
    behavior: SnackBarBehavior.floating,
    duration: Duration(seconds: error ? 6 : 3),
    backgroundColor: error ? Theme.of(context).colorScheme.error : null,
  ));
}

String _postLink(dynamic id) {
  final s = Api.I.server.endsWith('/') ? Api.I.server.substring(0, Api.I.server.length - 1) : Api.I.server;
  return '$s/community/p/$id/';
}

// ═══════════════════════════ small pieces ═══════════════════════════

class _Avatar extends StatelessWidget {
  const _Avatar(this.a, {this.radius = 18, this.medal = ''});
  final Map<String, dynamic> a;
  final double radius;
  final String medal;
  @override
  Widget build(BuildContext context) {
    final id = a['id'] == null ? 0 : toI(a['id']);
    return GestureDetector(
      onTap: id > 0 ? () => openCommunityMember(context, id) : null,
      child: Stack(clipBehavior: Clip.none, children: [
        Avatar(text: '${a['initials'] ?? '?'}', radius: radius, color: hexColor(a['color'] as String?)),
        Positioned(right: -4, bottom: -4, child: Text('${a['level_emoji'] ?? ''}', style: TextStyle(fontSize: radius * .62))),
        if (medal.isNotEmpty) Positioned(left: -6, top: -8, child: Text(medal, style: TextStyle(fontSize: radius * .75))),
      ]),
    );
  }
}

Widget _who(BuildContext context, Map<String, dynamic> a, String sub) {
  final cs = Theme.of(context).colorScheme;
  final badges = (a['badges'] as List? ?? const []).map((e) => '$e').toList();
  final id = a['id'] == null ? 0 : toI(a['id']);
  return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    Wrap(crossAxisAlignment: WrapCrossAlignment.center, spacing: 4, runSpacing: 2, children: [
      GestureDetector(
        onTap: id > 0 ? () => openCommunityMember(context, id) : null,
        child: Text('${a['name'] ?? 'Someone'}', style: const TextStyle(fontWeight: FontWeight.w800)),
      ),
      for (final b in badges.take(2)) _Badge(b),
    ]),
    if (sub.isNotEmpty) Text(sub, style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
  ]);
}

class _Badge extends StatelessWidget {
  const _Badge(this.text);
  final String text;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final staff = text == 'TapTap team';
    final top = text == 'Top helper';
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
      decoration: BoxDecoration(
        color: staff ? const Color(0xFF1769E0) : (top ? const Color(0xFFFFF2CC) : cs.surfaceContainerHighest),
        borderRadius: BorderRadius.circular(99),
      ),
      child: Text(
        '${top ? '🥇 ' : (text.startsWith('Solved') ? '✅ ' : '')}$text',
        style: TextStyle(fontSize: 10, fontWeight: FontWeight.w800, color: staff ? Colors.white : (top ? const Color(0xFF8A5A00) : cs.onSurfaceVariant)),
      ),
    );
  }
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

/// Every reaction, big, for a long press.
Future<String?> _pickReaction(BuildContext context, List<String> emojis, String mine) {
  HapticFeedback.mediumImpact();
  return showModalBottomSheet<String>(
    context: context,
    builder: (c) => SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 18, 12, 18),
        child: Row(mainAxisAlignment: MainAxisAlignment.spaceEvenly, children: [
          for (final e in emojis)
            InkResponse(
              radius: 30,
              onTap: () => Navigator.pop(c, e),
              child: AnimatedScale(
                scale: e == mine ? 1.25 : 1,
                duration: const Duration(milliseconds: 200),
                child: Container(
                  padding: const EdgeInsets.all(6),
                  decoration: e == mine
                      ? BoxDecoration(shape: BoxShape.circle, color: Theme.of(context).colorScheme.primaryContainer)
                      : null,
                  child: Text(e, style: const TextStyle(fontSize: 32)),
                ),
              ),
            ),
        ]),
      ),
    ),
  );
}

/// Text with tappable links (community links open in the app) and highlighted @mentions.
class RichBody extends StatefulWidget {
  const RichBody(this.text, {super.key, this.maxLines, this.selectable = false});
  final String text;
  final int? maxLines;
  final bool selectable;
  @override
  State<RichBody> createState() => _RichBodyState();
}

class _RichBodyState extends State<RichBody> {
  static final _re = RegExp(r"(https?://[^\s<>]+)|(@[A-ZÀ-ɏ][\wÀ-ɏ'.-]*(?: [A-ZÀ-ɏ][\wÀ-ɏ'.-]*)?)");
  final List<TapGestureRecognizer> _taps = [];

  @override
  void dispose() {
    for (final t in _taps) {
      t.dispose();
    }
    super.dispose();
  }

  void _open(String url) {
    final m = RegExp(r'/community/p/(\d+)').firstMatch(url);
    if (m != null) {
      openCommunityPost(context, int.parse(m.group(1)!));
      return;
    }
    final uri = Uri.tryParse(url);
    if (uri != null) launchUrl(uri, mode: LaunchMode.externalApplication);
  }

  @override
  Widget build(BuildContext context) {
    final old = List<TapGestureRecognizer>.of(_taps);
    _taps.clear();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      for (final t in old) {
        t.dispose();
      }
    });
    final cs = Theme.of(context).colorScheme;
    const base = TextStyle(fontSize: 15, height: 1.45);
    final spans = <InlineSpan>[];
    var at = 0;
    for (final m in _re.allMatches(widget.text)) {
      if (m.start > at) spans.add(TextSpan(text: widget.text.substring(at, m.start)));
      final hit = m.group(0)!;
      if (m.group(1) != null) {
        var url = hit;
        while (url.isNotEmpty && '.,;:!?)'.contains(url[url.length - 1])) {
          url = url.substring(0, url.length - 1);
        }
        final tap = TapGestureRecognizer()..onTap = () => _open(url);
        _taps.add(tap);
        spans.add(TextSpan(text: url, style: TextStyle(color: cs.primary, decoration: TextDecoration.underline), recognizer: tap));
        if (url.length < hit.length) spans.add(TextSpan(text: hit.substring(url.length)));
      } else {
        spans.add(TextSpan(
          text: hit,
          style: TextStyle(color: cs.primary, fontWeight: FontWeight.w700, backgroundColor: cs.primaryContainer.withValues(alpha: .35)),
        ));
      }
      at = m.end;
    }
    if (at < widget.text.length) spans.add(TextSpan(text: widget.text.substring(at)));
    final span = TextSpan(style: base.copyWith(color: cs.onSurface), children: spans);
    if (widget.selectable) return SelectableText.rich(span);
    return Text.rich(span, maxLines: widget.maxLines, overflow: widget.maxLines == null ? null : TextOverflow.ellipsis);
  }
}

/// One or several photos: swipe through them; a tap opens them full screen (pinch to zoom).
class PhotoStrip extends StatefulWidget {
  const PhotoStrip({super.key, required this.paths, this.height = 220});
  final List<String> paths;
  final double height;
  @override
  State<PhotoStrip> createState() => _PhotoStripState();
}

class _PhotoStripState extends State<PhotoStrip> {
  int _i = 0;

  Widget _img(String p, {BoxFit fit = BoxFit.cover}) => Image.network(
        Api.I.imageUrl(p),
        headers: Api.I.headers,
        fit: fit,
        width: double.infinity,
        errorBuilder: (_, __, ___) => const Center(child: Icon(Icons.broken_image_outlined)),
        loadingBuilder: (c, child, progress) => progress == null
            ? child
            : Container(color: Theme.of(c).colorScheme.surfaceContainerHighest, child: const Center(child: CircularProgressIndicator(strokeWidth: 2))),
      );

  void _open(int i) {
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => _PhotoViewer(paths: widget.paths, start: i), fullscreenDialog: true));
  }

  @override
  Widget build(BuildContext context) {
    final n = widget.paths.length;
    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(14),
        child: SizedBox(
          height: widget.height,
          child: Stack(children: [
            PageView.builder(
              itemCount: n,
              onPageChanged: (i) => setState(() => _i = i),
              itemBuilder: (_, i) => GestureDetector(onTap: () => _open(i), child: _img(widget.paths[i])),
            ),
            if (n > 1)
              Positioned(
                right: 8,
                top: 8,
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                  decoration: BoxDecoration(color: Colors.black54, borderRadius: BorderRadius.circular(99)),
                  child: Text('${_i + 1}/$n', style: const TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.w700)),
                ),
              ),
            if (n > 1)
              Positioned(
                bottom: 8,
                left: 0,
                right: 0,
                child: Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                  for (var i = 0; i < n; i++)
                    AnimatedContainer(
                      duration: const Duration(milliseconds: 200),
                      margin: const EdgeInsets.symmetric(horizontal: 3),
                      width: i == _i ? 16 : 7,
                      height: 7,
                      decoration: BoxDecoration(color: i == _i ? Colors.white : Colors.white54, borderRadius: BorderRadius.circular(99)),
                    ),
                ]),
              ),
          ]),
        ),
      ),
    );
  }
}

class _PhotoViewer extends StatefulWidget {
  const _PhotoViewer({required this.paths, required this.start});
  final List<String> paths;
  final int start;
  @override
  State<_PhotoViewer> createState() => _PhotoViewerState();
}

class _PhotoViewerState extends State<_PhotoViewer> {
  late final PageController _pc = PageController(initialPage: widget.start);
  late int _i = widget.start;

  @override
  void dispose() {
    _pc.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        foregroundColor: Colors.white,
        title: Text(widget.paths.length > 1 ? '${_i + 1} of ${widget.paths.length}' : 'Photo'),
      ),
      body: PageView.builder(
        controller: _pc,
        itemCount: widget.paths.length,
        onPageChanged: (i) => setState(() => _i = i),
        itemBuilder: (_, i) => InteractiveViewer(
          minScale: 1,
          maxScale: 5,
          child: Center(
            child: Image.network(Api.I.imageUrl(widget.paths[i]), headers: Api.I.headers, fit: BoxFit.contain,
                errorBuilder: (_, __, ___) => const Icon(Icons.broken_image_outlined, color: Colors.white54, size: 48)),
          ),
        ),
      ),
    );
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
    ['hot', '🔥 For you'],
    ['new', '🕑 New'],
    ['unanswered', '🙋 Unanswered'],
    ['ideas', '💡 Ideas'],
    ['following', '🔖 Following'],
    ['mine', '👤 Mine'],
  ];
  String _tab = 'hot';
  String _space = '';
  String _q = '';
  bool _searching = false;
  final _searchCtl = TextEditingController();
  final _scroll = ScrollController();
  final List<Map<String, dynamic>> _posts = [];
  List<Map<String, dynamic>> _spaces = [];
  List<Map<String, dynamic>> _kinds = [];
  List<Map<String, dynamic>> _top = [];
  List<String> _emojis = _defaultEmojis;
  Map<String, dynamic> _me = {};
  int _unread = 0;
  int _page = 1;
  bool _more = false;
  bool _loading = true;
  bool _loadingMore = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(_maybeMore);
    final saved = Store.I.peek(_base, _feedQuery(_tab, _space, _q));
    if (saved != null) _apply(saved, next: false);         // what the phone kept: on screen at once, also offline
    _load();
  }

  @override
  void dispose() {
    _scroll.dispose();
    _searchCtl.dispose();
    super.dispose();
  }

  void _maybeMore() {
    if (_more && !_loadingMore && _scroll.hasClients && _scroll.position.extentAfter < 700) _load(next: true);
  }

  void _apply(Map<String, dynamic> d, {required bool next}) {
    if (!next) _posts.clear();
    final seen = {for (final p in _posts) p['id']};
    _posts.addAll(asMaps(d['posts']).where((p) => !seen.contains(p['id'])));
    _page = math.max(1, toI(d['page']));
    _more = d['more'] == true;
    _spaces = asMaps(d['spaces']);
    _kinds = asMaps(d['kinds']);
    _top = asMaps(d['top']);
    final em = d['emojis'];
    if (em is List && em.isNotEmpty) _emojis = em.map((e) => '$e').toList();
    _me = _m(d['me']);
    _unread = toI(d['unread']);
    _loading = false;
  }

  Future<void> _load({bool next = false}) async {
    if (next) {
      setState(() => _loadingMore = true);
    } else {
      setState(() {
        _loading = _posts.isEmpty;
        _error = null;
      });
    }
    try {
      final q = _feedQuery(_tab, _space, _q, next ? _page + 1 : 1);
      // the first page of each tab is kept on the phone (not searches)
      final d = (next || _q.isNotEmpty) ? await Api.I.get(_base, query: q) : await Store.I.fetch(_base, query: q);
      if (!mounted) return;
      setState(() {
        _apply(d, next: next);
        _loadingMore = false;
      });
      context.read<AppState>().setCommunityUnread(_unread);
      if (!next) _LevelUp.check(context, _me);
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() {
        if (_posts.isEmpty || !(e.status == 0)) _error = e.message;
        _loading = false;
        _loadingMore = false;
      });
    }
  }

  void _switch({String? tab, String? space}) {
    HapticFeedback.selectionClick();
    setState(() {
      if (tab != null) _tab = tab;
      if (space != null) _space = space;
      _posts.clear();
      final saved = _q.isEmpty ? Store.I.peek(_base, _feedQuery(_tab, _space, _q)) : null;
      if (saved != null) _apply(saved, next: false);
    });
    _load();
    if (_scroll.hasClients) _scroll.jumpTo(0);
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
    final double pct = toI(_me['pct']).clamp(0, 100) / 100.0;
    return Card(
      child: InkWell(
        borderRadius: BorderRadius.circular(16),
        onTap: () => openCommunityMember(context, toI(_me['id'])),
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Text('${_me['level_emoji'] ?? '🌱'}', style: const TextStyle(fontSize: 28)),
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
              _MiniStat(n: toI(_me['posts']), label: 'posts'),
              _MiniStat(n: toI(_me['replies']), label: 'replies'),
              _MiniStat(n: toI(_me['solved']), label: 'solved'),
            ]),
            const SizedBox(height: 10),
            ClipRRect(
              borderRadius: BorderRadius.circular(99),
              child: TweenAnimationBuilder<double>(
                tween: Tween<double>(begin: 0, end: pct),
                duration: const Duration(milliseconds: 900),
                curve: Curves.easeOutCubic,
                builder: (_, v, __) => LinearProgressIndicator(value: v, minHeight: 7),
              ),
            ),
          ]),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final news = _posts.where((p) => p['pinned'] == true && p['kind'] == 'announce').toList();
    final showNews = news.isNotEmpty && (_tab == 'hot' || _tab == 'new') && _q.isEmpty;
    final list = showNews ? _posts.where((p) => !(p['pinned'] == true && p['kind'] == 'announce')).toList() : _posts;
    return Scaffold(
      appBar: AppBar(
        title: _searching
            ? TextField(
                controller: _searchCtl,
                autofocus: true,
                textInputAction: TextInputAction.search,
                decoration: const InputDecoration(hintText: 'Search the community', border: InputBorder.none),
                onSubmitted: (v) {
                  _q = v.trim();
                  _switch();
                },
              )
            : const Text('Community'),
        actions: [
          IconButton(
            tooltip: _searching ? 'Close search' : 'Search',
            onPressed: () {
              setState(() => _searching = !_searching);
              if (!_searching && _q.isNotEmpty) {
                _q = '';
                _searchCtl.clear();
                _switch();
              }
            },
            icon: Icon(_searching ? Icons.close : Icons.search),
          ),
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
        child: ListView(controller: _scroll, padding: const EdgeInsets.fromLTRB(12, 4, 12, 110), children: [
          if (!_searching) _meCard(),
          if (showNews) _NewsCarousel(posts: news, onOpen: (id) => _open(id)),
          if (_top.isNotEmpty && _tab == 'hot' && _space.isEmpty && _q.isEmpty) _Helpers(top: _top),
          SizedBox(
            height: 46,
            child: ListView(scrollDirection: Axis.horizontal, children: [
              for (final t in _tabs)
                Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: ChoiceChip(label: Text(t[1]), selected: _tab == t[0], onSelected: (_) => _switch(tab: t[0])),
                ),
            ]),
          ),
          SizedBox(
            height: 42,
            child: ListView(scrollDirection: Axis.horizontal, children: [
              Padding(
                padding: const EdgeInsets.only(right: 6),
                child: FilterChip(label: const Text('🌍 All'), selected: _space.isEmpty, onSelected: (_) => _switch(space: '')),
              ),
              for (final s in _spaces)
                Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: FilterChip(
                    label: Text('${s['emoji']} ${s['name']}'),
                    selected: _space == '${s['slug']}',
                    onSelected: (_) => _switch(space: _space == '${s['slug']}' ? '' : '${s['slug']}'),
                  ),
                ),
            ]),
          ),
          if (_q.isNotEmpty)
            Padding(padding: const EdgeInsets.fromLTRB(4, 6, 4, 2), child: Text('Results for “$_q”', style: const TextStyle(fontWeight: FontWeight.w800))),
          const SizedBox(height: 6),
          if (_error != null) ErrorCard(message: _error!, onRetry: _load),
          if (_loading && _posts.isEmpty) ...[
            const SkeletonCard(height: 150),
            const SizedBox(height: 10),
            const SkeletonCard(height: 150),
          ],
          if (!_loading && _error == null && list.isEmpty)
            Padding(
              padding: const EdgeInsets.all(28),
              child: Column(children: [
                const Text('💬', style: TextStyle(fontSize: 40)),
                const SizedBox(height: 8),
                Text(
                  _q.isNotEmpty
                      ? 'Nothing found for “$_q”.'
                      : (_tab == 'unanswered'
                          ? 'Every question has an answer. 🎉'
                          : (_tab == 'following' ? 'Posts you write, reply to or bookmark show up here.' : 'Nothing here yet — be the first to post!')),
                  textAlign: TextAlign.center,
                ),
              ]),
            ),
          for (final p in list) PostCard(key: ValueKey('p${p['id']}'), post: p, emojis: _emojis, onOpen: () => _open(toI(p['id']))),
          if (_loadingMore) const Padding(padding: EdgeInsets.all(16), child: Center(child: CircularProgressIndicator(strokeWidth: 2))),
          if (!_more && list.length > 6)
            Padding(
              padding: const EdgeInsets.all(16),
              child: Center(child: Text("You're all caught up ✨", style: TextStyle(color: Theme.of(context).colorScheme.onSurfaceVariant))),
            ),
        ]),
      ),
    );
  }
}

class _MiniStat extends StatelessWidget {
  const _MiniStat({required this.n, required this.label});
  final int n;
  final String label;
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(left: 10),
        child: Column(children: [
          Text('$n', style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 15)),
          Text(label, style: TextStyle(fontSize: 10, color: Theme.of(context).colorScheme.onSurfaceVariant)),
        ]),
      );
}

/// TapTap news, pinned: big cards you swipe through.
class _NewsCarousel extends StatefulWidget {
  const _NewsCarousel({required this.posts, required this.onOpen});
  final List<Map<String, dynamic>> posts;
  final void Function(int id) onOpen;
  @override
  State<_NewsCarousel> createState() => _NewsCarouselState();
}

class _NewsCarouselState extends State<_NewsCarousel> {
  final _pc = PageController(viewportFraction: .92);
  int _i = 0;

  @override
  void dispose() {
    _pc.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final n = widget.posts.length;
    return Padding(
      padding: const EdgeInsets.only(top: 4, bottom: 8),
      child: Column(children: [
        SizedBox(
          height: 128,
          child: PageView.builder(
            controller: _pc,
            itemCount: n,
            onPageChanged: (i) => setState(() => _i = i),
            itemBuilder: (_, i) {
              final p = widget.posts[i];
              return Padding(
                padding: const EdgeInsets.symmetric(horizontal: 4),
                child: InkWell(
                  borderRadius: BorderRadius.circular(18),
                  onTap: () => widget.onOpen(toI(p['id'])),
                  child: Ink(
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(18),
                      gradient: const LinearGradient(colors: [Color(0xFF0B3A8A), Color(0xFF1769E0), Color(0xFF13A3C8)]),
                    ),
                    child: Padding(
                      padding: const EdgeInsets.all(14),
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Row(children: [
                          const Text('📣 TapTap news', style: TextStyle(color: Colors.white70, fontWeight: FontWeight.w800, fontSize: 12)),
                          const Spacer(),
                          Text(ago(p['at']), style: const TextStyle(color: Colors.white70, fontSize: 12)),
                        ]),
                        const SizedBox(height: 6),
                        Text('${p['title']}', maxLines: 2, overflow: TextOverflow.ellipsis,
                            style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w900, fontSize: 17, height: 1.2)),
                        const Spacer(),
                        Row(children: [
                          Text('${toI(p['replies'])} repl${toI(p['replies']) == 1 ? 'y' : 'ies'}',
                              style: const TextStyle(color: Colors.white70, fontSize: 12)),
                          const Spacer(),
                          const Text('Read →', style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800)),
                        ]),
                      ]),
                    ),
                  ),
                ),
              );
            },
          ),
        ),
        if (n > 1)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Row(mainAxisAlignment: MainAxisAlignment.center, children: [
              for (var i = 0; i < n; i++)
                AnimatedContainer(
                  duration: const Duration(milliseconds: 200),
                  margin: const EdgeInsets.symmetric(horizontal: 3),
                  width: i == _i ? 16 : 6,
                  height: 6,
                  decoration: BoxDecoration(
                    color: i == _i ? Theme.of(context).colorScheme.primary : Theme.of(context).colorScheme.outlineVariant,
                    borderRadius: BorderRadius.circular(99),
                  ),
                ),
            ]),
          ),
      ]),
    );
  }
}

/// This month's most helpful people, with medals.
class _Helpers extends StatelessWidget {
  const _Helpers({required this.top});
  final List<Map<String, dynamic>> top;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    const medals = ['🥇', '🥈', '🥉'];
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(4, 4, 4, 8),
          child: Text('🏅 Top helpers this month', style: TextStyle(fontWeight: FontWeight.w800, color: cs.onSurfaceVariant, fontSize: 13)),
        ),
        SizedBox(
          height: 84,
          child: ListView(scrollDirection: Axis.horizontal, children: [
            for (var i = 0; i < top.length; i++)
              SizedBox(
                width: 76,
                child: Column(children: [
                  _Avatar(top[i], radius: 22, medal: i < 3 ? medals[i] : ''),
                  const SizedBox(height: 6),
                  Text('${top[i]['name']}'.split(' ').first, maxLines: 1, overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700)),
                  Text('${top[i]['score']} pts', style: TextStyle(fontSize: 11, color: cs.primary, fontWeight: FontWeight.w800)),
                ]),
              ),
          ]),
        ),
      ]),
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
  bool _burst = false;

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
    HapticFeedback.lightImpact();
    final d = await _act({'action': 'react', 'emoji': e});
    if (d == null || !mounted) return;
    setState(() {
      p['reactions'] = _m(d['reactions']);
      p['mine'] = '${d['mine'] ?? ''}';
      p['votes'] = toI(_m(d['reactions'])['👍']);
    });
  }

  /// Double tap: ❤️ (never takes a ❤️ away — that is what a tap on the reaction is for).
  Future<void> _love() async {
    final want = p['kind'] == 'idea' ? '👍' : '❤️';
    HapticFeedback.mediumImpact();
    setState(() => _burst = true);
    Timer(const Duration(milliseconds: 750), () {
      if (mounted) setState(() => _burst = false);
    });
    if ('${p['mine'] ?? ''}' != want) await _react(want);
  }

  Future<void> _hold() async {
    final e = await _pickReaction(context, widget.emojis, '${p['mine'] ?? ''}');
    if (e != null) await _react(e);
  }

  Future<void> _vote(int i) async {
    HapticFeedback.selectionClick();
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

  void _copy() {
    Clipboard.setData(ClipboardData(text: _postLink(p['id'])));
    HapticFeedback.selectionClick();
    _toast(context, 'Link copied — paste it in WhatsApp or anywhere');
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
    final rows = asMaps(poll['rows']);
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
                      child: TweenAnimationBuilder<double>(
                        tween: Tween<double>(begin: 0, end: (toI(o['pct']) / 100).clamp(0.0, 1.0).toDouble()),
                        duration: const Duration(milliseconds: 700),
                        curve: Curves.easeOutCubic,
                        builder: (_, v, __) => FractionallySizedBox(
                          alignment: Alignment.centerLeft,
                          widthFactor: v,
                          child: Container(
                            decoration: BoxDecoration(
                              color: o['lead'] == true ? cs.primaryContainer : cs.surfaceContainerHighest,
                              borderRadius: BorderRadius.circular(11),
                            ),
                          ),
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
        onDoubleTap: _love,
        onLongPress: _hold,
        child: Stack(children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 12, 14, 6),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                _Avatar(a),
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
                  child: RichBody('${p['body']}', maxLines: widget.full ? null : 6, selectable: widget.full),
                ),
              if (images.isNotEmpty) PhotoStrip(paths: images, height: widget.full ? 300 : 210),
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
                else
                  Expanded(
                    child: Wrap(spacing: 4, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
                      for (final r in reactions)
                        InkWell(
                          borderRadius: BorderRadius.circular(99),
                          onTap: () => _react(r.key),
                          child: AnimatedContainer(
                            duration: const Duration(milliseconds: 200),
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                            decoration: BoxDecoration(
                              border: Border.all(color: r.key == mine ? cs.primary : cs.outlineVariant),
                              color: r.key == mine ? cs.primaryContainer : null,
                              borderRadius: BorderRadius.circular(99),
                            ),
                            child: Text('${r.key} ${r.value}', style: const TextStyle(fontSize: 13)),
                          ),
                        ),
                      InkResponse(
                        onTap: _hold,
                        radius: 20,
                        child: Padding(
                          padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                          child: Icon(Icons.add_reaction_outlined, size: 20, color: cs.onSurfaceVariant),
                        ),
                      ),
                    ]),
                  ),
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
                IconButton(
                  tooltip: 'Copy link',
                  visualDensity: VisualDensity.compact,
                  onPressed: _copy,
                  icon: Icon(Icons.ios_share, size: 20, color: cs.onSurfaceVariant),
                ),
              ]),
            ]),
          ),
          Positioned.fill(
            child: IgnorePointer(
              child: Center(
                child: AnimatedScale(
                  scale: _burst ? 1.0 : 0.3,
                  duration: const Duration(milliseconds: 300),
                  curve: Curves.elasticOut,
                  child: AnimatedOpacity(
                    opacity: _burst ? 1 : 0,
                    duration: const Duration(milliseconds: 250),
                    child: Text(idea ? '▲' : '❤️',
                        style: TextStyle(fontSize: 90, color: idea ? const Color(0xFF6B2FD1) : null, shadows: const [Shadow(blurRadius: 18, color: Colors.black26)])),
                  ),
                ),
              ),
            ),
          ),
        ]),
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
  int _fresh = 0;                                   // replies that came in while you were reading
  Timer? _live;
  Timer? _mentionWait;
  List<Map<String, dynamic>> _people = [];
  final Set<int> _mentions = {};
  final _text = TextEditingController();
  final _scroll = ScrollController();
  final _focus = FocusNode();

  String get _path => '$_base${widget.id}/';

  @override
  void initState() {
    super.initState();
    _load();
    _live = Timer.periodic(const Duration(seconds: 20), (_) => _load(quiet: true));
  }

  @override
  void dispose() {
    _live?.cancel();
    _mentionWait?.cancel();
    _text.dispose();
    _scroll.dispose();
    _focus.dispose();
    super.dispose();
  }

  Future<void> _load({bool quiet = false}) async {
    try {
      final d = await Api.I.get(_path);
      if (!mounted) return;
      final replies = asMaps(d['replies']);
      final nearEnd = !_scroll.hasClients || _scroll.position.extentAfter < 200;
      setState(() {
        if (quiet && replies.length > _replies.length && !nearEnd) _fresh += replies.length - _replies.length;
        _post = _m(d['post']);
        _replies = replies;
        _can = _m(d['can']);
        final em = d['emojis'];
        if (em is List && em.isNotEmpty) _emojis = em.map((e) => '$e').toList();
        _error = null;
      });
      context.read<AppState>().setCommunityUnread(toI(d['unread']));
    } on ApiError catch (e) {
      if (mounted && !quiet) setState(() => _error = e.message);
    }
  }

  void _toEnd() {
    setState(() => _fresh = 0);
    Future.delayed(const Duration(milliseconds: 80), () {
      if (_scroll.hasClients) _scroll.animateTo(_scroll.position.maxScrollExtent, duration: const Duration(milliseconds: 350), curve: Curves.easeOut);
    });
  }

  Future<Map<String, dynamic>?> _act(Map<String, dynamic> body) async {
    try {
      return await Api.I.post(_path, body);
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
      return null;
    }
  }

  // ── @mentions: suggestions while typing ──
  void _typed(String v) {
    final caret = _text.selection.baseOffset < 0 ? v.length : _text.selection.baseOffset;
    final m = RegExp(r"(^|\s)@([\wÀ-ɏ .'-]{0,24})$").firstMatch(v.substring(0, math.min(caret, v.length)));
    _mentionWait?.cancel();
    if (m == null) {
      if (_people.isNotEmpty) setState(() => _people = []);
      return;
    }
    final q = m.group(2)!.trimRight();
    _mentionWait = Timer(const Duration(milliseconds: 220), () async {
      try {
        final d = await Api.I.get('${_base}people/', query: {'post': '${widget.id}', 'q': q});
        if (mounted) setState(() => _people = asMaps(d['people']));
      } on ApiError {
        // suggestions are a nicety
      }
    });
  }

  void _mention(Map<String, dynamic> person) {
    final v = _text.text;
    final caret = _text.selection.baseOffset < 0 ? v.length : _text.selection.baseOffset;
    final before = v.substring(0, caret);
    final at = before.lastIndexOf('@');
    if (at < 0) return;
    final name = '${person['name']}';
    final next = '${before.substring(0, at)}@$name ${v.substring(caret)}';
    _text.value = TextEditingValue(text: next, selection: TextSelection.collapsed(offset: at + name.length + 2));
    _mentions.add(toI(person['id']));
    HapticFeedback.selectionClick();
    setState(() => _people = []);
  }

  void _replyTo(Map<String, dynamic> r) {
    HapticFeedback.mediumImpact();
    final a = _m(r['author']);
    setState(() => _to = r);
    final name = '${a['name'] ?? ''}';
    if (name.isNotEmpty && a['id'] != null && toI(a['id']) != toI(_can['me']) && !_text.text.contains('@$name')) {
      _text.text = '@$name ${_text.text}';
      _text.selection = TextSelection.collapsed(offset: _text.text.length);
      _mentions.add(toI(a['id']));
    }
    _focus.requestFocus();
  }

  Future<void> _send() async {
    final body = _text.text.trim();
    if (body.isEmpty && _photo == null) return;
    setState(() => _sending = true);
    try {
      final mentions = _mentions.where((id) => body.contains('@')).toList();
      if (_photo != null) {
        await Api.I.upload(_path, {
          'action': 'reply',
          'body': body,
          'parent': '${_to?['id'] ?? ''}',
          'mentions': mentions.join(','),
        }, _photo!, field: 'photo');
      } else {
        await Api.I.post(_path, {'action': 'reply', 'body': body, if (_to != null) 'parent': _to!['id'], 'mentions': mentions});
      }
      HapticFeedback.lightImpact();
      _text.clear();
      setState(() {
        _to = null;
        _photo = null;
        _mentions.clear();
        _people = [];
      });
      await _load();
      _toEnd();
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _pick() async {
    final src = await showModalBottomSheet<ImageSource>(
      context: context,
      builder: (c) => SafeArea(
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          ListTile(leading: const Icon(Icons.photo_camera_outlined), title: const Text('Take a photo'), onTap: () => Navigator.pop(c, ImageSource.camera)),
          ListTile(leading: const Icon(Icons.photo_library_outlined), title: const Text('From the gallery'), onTap: () => Navigator.pop(c, ImageSource.gallery)),
        ]),
      ),
    );
    if (src == null) return;
    final x = await ImagePicker().pickImage(source: src, maxWidth: 1600, imageQuality: 82);
    if (x != null && mounted) setState(() => _photo = File(x.path));
  }

  Future<void> _reactReply(Map<String, dynamic> r, String e) async {
    HapticFeedback.lightImpact();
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
    HapticFeedback.heavyImpact();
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

  void _askFit() {
    final p = _post;
    final ask = communityAskFit;
    if (p == null || ask == null) return;
    final q = [p['title'], p['body']].where((x) => '${x ?? ''}'.trim().isNotEmpty).join('\n\n');
    Navigator.of(context).popUntil((r) => r.isFirst);
    ask(q);
  }

  Widget _replyTile(Map<String, dynamic> r) {
    final cs = Theme.of(context).colorScheme;
    final dark = Theme.of(context).brightness == Brightness.dark;
    final a = _m(r['author']);
    final parent = _m(r['parent']);
    final reactions = _m(r['reactions']).entries.toList()..sort((x, y) => toI(y.value).compareTo(toI(x.value)));
    final mine = '${r['mine'] ?? ''}';
    final isAnswer = r['answer'] == true;
    final postAuthor = toI(_m(_post?['author'])['id']);
    final images = (r['images'] as List? ?? const []).map((e) => '$e').toList();
    final own = toI(a['id']) == toI(_can['me']);
    return GestureDetector(
      // swipe a reply to the right to answer it
      onHorizontalDragEnd: _can['reply'] == true
          ? (d) {
              if ((d.primaryVelocity ?? 0) > 250) _replyTo(r);
            }
          : null,
      onDoubleTap: () {
        if (mine != '❤️') _reactReply(r, '❤️');
      },
      onLongPress: () async {
        final e = await _pickReaction(context, _emojis, mine);
        if (e != null) await _reactReply(r, e);
      },
      child: Container(
        margin: const EdgeInsets.only(bottom: 8),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: isAnswer ? const Color(0xFFE4F7EE).withValues(alpha: dark ? .15 : 1.0) : cs.surfaceContainerLow,
          border: Border.all(color: isAnswer ? const Color(0xFF7CCBA2) : cs.outlineVariant.withValues(alpha: .5)),
          borderRadius: BorderRadius.circular(16),
        ),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          _Avatar(a, radius: 15),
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
                    if (v == 'reply') _replyTo(r);
                  },
                  itemBuilder: (_) => [
                    if (_can['reply'] == true) const PopupMenuItem(value: 'reply', child: Text('Reply')),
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
                    border: Border(left: BorderSide(color: cs.primary.withValues(alpha: .5), width: 3)),
                    color: cs.surfaceContainerHighest.withValues(alpha: .5),
                  ),
                  child: Text('${parent['name']}: ${parent['text']}', maxLines: 2, overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
                ),
              if ('${r['body'] ?? ''}'.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: RichBody('${r['body']}')),
              if (images.isNotEmpty) PhotoStrip(paths: images, height: 200),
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
      ),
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
          if (_people.isNotEmpty)
            SizedBox(
              height: 44,
              child: ListView(scrollDirection: Axis.horizontal, children: [
                for (final x in _people)
                  Padding(
                    padding: const EdgeInsets.only(right: 6),
                    child: ActionChip(
                      avatar: CircleAvatar(child: Text('${x['initials']}', style: const TextStyle(fontSize: 10))),
                      label: Text('${x['name']} ${x['level'] ?? ''}'),
                      onPressed: () => _mention(x),
                    ),
                  ),
              ]),
            ),
          if (_to != null)
            Row(children: [
              Icon(Icons.reply, size: 16, color: cs.primary),
              const SizedBox(width: 4),
              Expanded(child: Text('Replying to ${_m(_to!['author'])['name']}', style: TextStyle(fontSize: 12, color: cs.primary))),
              IconButton(visualDensity: VisualDensity.compact, onPressed: () => setState(() => _to = null), icon: const Icon(Icons.close, size: 18)),
            ]),
          if (_photo != null)
            Row(children: [
              ClipRRect(borderRadius: BorderRadius.circular(8), child: Image.file(_photo!, width: 48, height: 48, fit: BoxFit.cover)),
              IconButton(onPressed: () => setState(() => _photo = null), icon: const Icon(Icons.close, size: 18)),
            ]),
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            IconButton(tooltip: 'Add a photo', onPressed: _sending ? null : _pick, icon: const Icon(Icons.add_a_photo_outlined)),
            Expanded(
              child: TextField(
                controller: _text,
                focusNode: _focus,
                minLines: 1,
                maxLines: 5,
                maxLength: 4000,
                onChanged: _typed,
                textCapitalization: TextCapitalization.sentences,
                decoration: InputDecoration(
                  hintText: _post?['kind'] == 'question' && _post?['solved'] != true ? 'Know the answer? Type @ to mention' : 'Write a reply — @ to mention',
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
    final app = context.watch<AppState>();
    final askFit = p != null && p['kind'] == 'question' && p['solved'] != true && communityAskFit != null && app.canDo('fit');
    return Scaffold(
      appBar: AppBar(
        title: Text(p == null ? 'Community' : '${space['emoji']} ${space['name']}'),
        actions: [
          if (p != null)
            PopupMenuButton<String>(
              onSelected: (v) {
                if (v == 'copy') {
                  Clipboard.setData(ClipboardData(text: _postLink(p['id'])));
                  _toast(context, 'Link copied');
                }
                if (v == 'edit') _edit();
                if (v == 'delete') _delete();
                if (v == 'report') _report(context, _path);
              },
              itemBuilder: (_) => [
                const PopupMenuItem(value: 'copy', child: Text('Copy link')),
                if (_can['edit'] == true) const PopupMenuItem(value: 'edit', child: Text('Edit')),
                if (_can['edit'] == true) const PopupMenuItem(value: 'delete', child: Text('Delete')),
                if (toI(_m(p['author'])['id']) != toI(_can['me'])) const PopupMenuItem(value: 'report', child: Text('Report')),
              ],
            ),
        ],
      ),
      body: Column(children: [
        Expanded(
          child: Stack(children: [
            RefreshIndicator(
              onRefresh: _load,
              child: ListView(controller: _scroll, padding: const EdgeInsets.fromLTRB(12, 8, 12, 24), children: [
                if (_error != null) ErrorCard(message: _error!, onRetry: _load),
                if (p == null && _error == null) const SkeletonCard(height: 220),
                if (p != null) PostCard(key: ValueKey('full${p['id']}${p['reactions']}'), post: p, emojis: _emojis, full: true),
                if (answer.isNotEmpty)
                  Card(
                    color: const Color(0xFFE4F7EE).withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .15 : 1.0),
                    child: ListTile(
                      leading: const Icon(Icons.check_circle, color: Color(0xFF11824F)),
                      title: const Text('The answer', style: TextStyle(fontWeight: FontWeight.w800, color: Color(0xFF11824F))),
                      subtitle: Text('${answer.first['body']}\n— ${_m(answer.first['author'])['name']}', maxLines: 6, overflow: TextOverflow.ellipsis),
                    ),
                  ),
                if (askFit)
                  Card(
                    child: ListTile(
                      leading: const Icon(Icons.auto_awesome, color: Color(0xFF7C3AED)),
                      title: const Text('Waiting for an answer?', style: TextStyle(fontWeight: FontWeight.w800)),
                      subtitle: const Text('Ask Fit for a first idea while the community answers.'),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: _askFit,
                    ),
                  ),
                if (p != null)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(4, 12, 4, 8),
                    child: Row(children: [
                      Expanded(
                        child: Text(
                          _replies.isEmpty
                              ? (p['kind'] == 'question' ? 'No answer yet — you might be the one who knows!' : 'Be the first to reply.')
                              : '${_replies.length} repl${_replies.length == 1 ? 'y' : 'ies'}',
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                      ),
                      if (_replies.isNotEmpty && _can['reply'] == true)
                        Text('Swipe a reply → to answer it', style: TextStyle(fontSize: 11, color: Theme.of(context).colorScheme.onSurfaceVariant)),
                    ]),
                  ),
                for (final r in _replies) _replyTile(r),
              ]),
            ),
            if (_fresh > 0)
              Positioned(
                bottom: 12,
                left: 0,
                right: 0,
                child: Center(
                  child: FilledButton.icon(
                    onPressed: _toEnd,
                    icon: const Icon(Icons.arrow_downward, size: 18),
                    label: Text('$_fresh new repl${_fresh == 1 ? 'y' : 'ies'}'),
                  ),
                ),
              ),
          ]),
        ),
        if (p != null && _can['reply'] == true) _composer(),
      ]),
    );
  }
}

// ═══════════════════════════ writing a post ═══════════════════════════

class ComposeSheet extends StatefulWidget {
  const ComposeSheet(
      {super.key, required this.spaces, required this.kinds, this.space = '', this.kind = '', this.title = '', this.body = ''});
  final List<Map<String, dynamic>> spaces;
  final List<Map<String, dynamic>> kinds;
  final String space;
  final String kind;
  final String title;
  final String body;
  @override
  State<ComposeSheet> createState() => _ComposeSheetState();
}

class _ComposeSheetState extends State<ComposeSheet> {
  static Map<String, dynamic>? _draft;          // what you were writing when the sheet closed: it waits for you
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
  static const _starters = {
    'question': ['How do I …?', 'My router …', 'Which is better: …?', 'Has anyone tried …?'],
    'tip': ['What worked for me: ', 'A quick fix for ', 'Save money on '],
    'win': ['🎉 New hotspot at ', '📈 Record day: ', '🙌 Thank you '],
    'post': ['Hello from ', 'Good morning owners! '],
    'idea': ['It would help if TapTap could '],
  };
  String _kind = 'post';
  late String _space;
  int _days = 7;
  final _title = TextEditingController();
  final _body = TextEditingController();
  final List<TextEditingController> _opts = [TextEditingController(), TextEditingController()];
  final List<File> _photos = [];
  bool _busy = false;
  bool _posted = false;
  bool _restored = false;
  List<Map<String, dynamic>> _similar = [];
  Timer? _simWait;

  bool get _staff => widget.kinds.any((k) => k['kind'] == 'announce');
  List<Map<String, dynamic>> get _spaces => widget.spaces.where((s) => s['staff_only'] != true || _staff).toList();

  @override
  void initState() {
    super.initState();
    final spaces = _spaces;
    _space = widget.space.isNotEmpty && spaces.any((s) => s['slug'] == widget.space)
        ? widget.space
        : (spaces.any((s) => s['slug'] == 'general') ? 'general' : (spaces.isEmpty ? '' : '${spaces.first['slug']}'));
    if (widget.kind.isNotEmpty && widget.kinds.any((k) => k['kind'] == widget.kind)) _kind = widget.kind;
    if (widget.title.isNotEmpty || widget.body.isNotEmpty) {
      _title.text = widget.title;
      _body.text = widget.body;
    } else if (_draft != null) {
      final d = _draft!;
      _kind = '${d['kind'] ?? _kind}';
      if (spaces.any((s) => s['slug'] == d['space'])) _space = '${d['space']}';
      _title.text = '${d['title'] ?? ''}';
      _body.text = '${d['body'] ?? ''}';
      _restored = true;
    }
    _title.addListener(_titleChanged);
  }

  @override
  void dispose() {
    if (!_posted && (_title.text.trim().isNotEmpty || _body.text.trim().isNotEmpty)) {
      _draft = {'kind': _kind, 'space': _space, 'title': _title.text, 'body': _body.text};
    }
    _simWait?.cancel();
    _title.dispose();
    _body.dispose();
    for (final c in _opts) {
      c.dispose();
    }
    super.dispose();
  }

  void _titleChanged() {
    _simWait?.cancel();
    final q = _title.text.trim();
    if (_kind != 'question' || q.length < 8) {
      if (_similar.isNotEmpty) setState(() => _similar = []);
      return;
    }
    _simWait = Timer(const Duration(milliseconds: 500), () async {
      try {
        final d = await Api.I.get('${_base}similar/', query: {'q': q});
        if (mounted) setState(() => _similar = asMaps(d['rows']));
      } on ApiError {
        // a nicety only
      }
    });
  }

  void _insert(String text) {
    final ctl = _kind == 'question' && _title.text.trim().isEmpty ? _title : _body;
    final v = ctl.text;
    ctl.text = v.isEmpty ? text : '$v${v.endsWith('\n') || v.endsWith(' ') ? '' : ' '}$text';
    ctl.selection = TextSelection.collapsed(offset: ctl.text.length);
    HapticFeedback.selectionClick();
  }

  /// "Add today's sales" on a win: the day as this phone has it.
  String? _todayLine(AppState app) {
    if (!app.canDo('sales')) return null;
    final s = Store.I.peek(Pages.sales, Pages.day(DateUtils.dateOnly(DateTime.now())));
    if (s == null) return null;
    final total = toD(s['total']);
    final count = toI(s['count']);
    if (total <= 0) return null;
    return 'Today so far: ${money(total, app.currency)} from $count voucher${count == 1 ? '' : 's'} 🎉';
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
      if (_photos.isNotEmpty) {
        d = await Api.I.uploadFiles(_base, {
          'space': _space,
          'kind': _kind,
          'title': _title.text.trim(),
          'body': _body.text.trim(),
          'options': options.join('\n'),
          'days': '$_days',
        }, _photos);
      } else {
        d = await Api.I.post(_base, {
          'space': _space,
          'kind': _kind,
          'title': _title.text.trim(),
          'body': _body.text.trim(),
          'options': options,
          'days': '$_days',
        });
      }
      _posted = true;
      _draft = null;
      HapticFeedback.mediumImpact();
      if (mounted) Navigator.of(context).pop(toI(d['id']));
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _addPhotos({required bool camera}) async {
    final room = 4 - _photos.length;
    if (room <= 0) {
      _toast(context, 'Up to 4 photos');
      return;
    }
    final picker = ImagePicker();
    final List<XFile> picked;
    if (camera) {
      final x = await picker.pickImage(source: ImageSource.camera, maxWidth: 1600, imageQuality: 82);
      picked = x == null ? <XFile>[] : <XFile>[x];
    } else {
      picked = await picker.pickMultiImage(maxWidth: 1600, imageQuality: 82);
    }
    if (!mounted || picked.isEmpty) return;
    setState(() => _photos.addAll(picked.take(room).map((x) => File(x.path))));
    if (picked.length > room) _toast(context, 'Up to 4 photos — the first $room were added');
  }

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final spaces = _spaces;
    final cs = Theme.of(context).colorScheme;
    final today = _kind == 'win' ? _todayLine(app) : null;
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
          Row(children: [
            const Expanded(child: Text('Share with the community', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800))),
            IconButton(onPressed: () => Navigator.pop(context), icon: const Icon(Icons.close)),
          ]),
          if (_restored)
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: Row(children: [
                Icon(Icons.history, size: 16, color: cs.primary),
                const SizedBox(width: 4),
                Expanded(child: Text('Your draft is back', style: TextStyle(fontSize: 12, color: cs.primary))),
                TextButton(
                  onPressed: () => setState(() {
                    _title.clear();
                    _body.clear();
                    _draft = null;
                    _restored = false;
                  }),
                  child: const Text('Start over'),
                ),
              ]),
            ),
          Wrap(spacing: 6, runSpacing: 6, children: [
            for (final k in widget.kinds)
              ChoiceChip(
                label: Text('${_icons['${k['kind']}'] ?? '💬'} ${k['label']}'),
                selected: _kind == k['kind'],
                onSelected: (_) => setState(() {
                  _kind = '${k['kind']}';
                  _similar = [];
                  if (_kind == 'idea' && spaces.any((s) => s['slug'] == 'ideas')) _space = 'ideas';
                  if (_kind == 'announce' && spaces.any((s) => s['slug'] == 'news')) _space = 'news';
                  if (_kind == 'win' && spaces.any((s) => s['slug'] == 'wins')) _space = 'wins';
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
          if (_similar.isNotEmpty)
            Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(color: const Color(0xFFFFF8E6).withValues(alpha: Theme.of(context).brightness == Brightness.dark ? .12 : 1.0),
                  borderRadius: BorderRadius.circular(12)),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                const Text('Already asked — maybe it is answered:', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 12)),
                for (final s in _similar)
                  InkWell(
                    onTap: () => openCommunityPost(context, toI(s['id'])),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(vertical: 4),
                      child: Text('${s['solved'] == true ? '✅' : '💬'} ${s['title']} (${s['replies']})', style: const TextStyle(fontSize: 13)),
                    ),
                  ),
              ]),
            ),
          if ((_starters[_kind] ?? const []).isNotEmpty || today != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Wrap(spacing: 6, runSpacing: 6, children: [
                if (today != null)
                  ActionChip(avatar: const Icon(Icons.insights, size: 16), label: const Text("Add today's sales"), onPressed: () => _insert(today)),
                for (final s in _starters[_kind] ?? const <String>[])
                  ActionChip(label: Text(s.trim()), visualDensity: VisualDensity.compact, onPressed: () => _insert(s)),
              ]),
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
            Row(children: [
              if (_opts.length < 6)
                TextButton.icon(
                  onPressed: () => setState(() => _opts.add(TextEditingController())),
                  icon: const Icon(Icons.add),
                  label: const Text('Add a choice'),
                ),
              const Spacer(),
              DropdownButton<int>(
                value: _days,
                items: const [
                  DropdownMenuItem(value: 1, child: Text('Open 1 day')),
                  DropdownMenuItem(value: 3, child: Text('3 days')),
                  DropdownMenuItem(value: 7, child: Text('7 days')),
                  DropdownMenuItem(value: 30, child: Text('30 days')),
                ],
                onChanged: (v) => setState(() => _days = v ?? 7),
              ),
            ]),
          ],
          if (_photos.isNotEmpty)
            SizedBox(
              height: 76,
              child: ListView(scrollDirection: Axis.horizontal, children: [
                for (var i = 0; i < _photos.length; i++)
                  Padding(
                    padding: const EdgeInsets.only(right: 8, top: 6),
                    child: Stack(clipBehavior: Clip.none, children: [
                      ClipRRect(borderRadius: BorderRadius.circular(10), child: Image.file(_photos[i], width: 66, height: 66, fit: BoxFit.cover)),
                      Positioned(
                        right: -8,
                        top: -8,
                        child: InkWell(
                          onTap: () => setState(() => _photos.removeAt(i)),
                          child: const CircleAvatar(radius: 11, backgroundColor: Colors.black87, child: Icon(Icons.close, size: 14, color: Colors.white)),
                        ),
                      ),
                    ]),
                  ),
              ]),
            ),
          Row(children: [
            IconButton(tooltip: 'Take a photo', onPressed: _busy ? null : () => _addPhotos(camera: true), icon: const Icon(Icons.photo_camera_outlined)),
            IconButton(tooltip: 'Photos from the gallery', onPressed: _busy ? null : () => _addPhotos(camera: false), icon: const Icon(Icons.photo_library_outlined)),
            Text('${_photos.length}/4', style: TextStyle(fontSize: 12, color: cs.onSurfaceVariant)),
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
        _rows = asMaps(d['rows']);
        _unread = toI(d['unread']);
        _loading = false;
        _error = null;
      });
      context.read<AppState>().setCommunityUnread(_unread);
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
      HapticFeedback.selectionClick();
      _load();
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    }
  }

  Widget _tile(Map<String, dynamic> n) {
    final cs = Theme.of(context).colorScheme;
    final kind = '${n['kind']}';
    final text = '${n['text']}';
    final icon = (kind == 'idea' || kind == 'answer') ? '' : '${_icons[kind] ?? ''} ';
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: ListTile(
        tileColor: n['read'] == true ? null : cs.primaryContainer.withValues(alpha: .35),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
        leading: n['actor'] == null ? CircleAvatar(child: Text(_icons[kind] ?? '📣')) : _Avatar(_m(n['actor'])),
        title: Text('$icon$text'),
        subtitle: Text(ago(n['at'])),
        onTap: n['post'] == null
            ? null
            : () async {
                await openCommunityPost(context, toI(n['post']));
                if (mounted) _load();
              },
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final fresh = _rows.where((n) => n['read'] != true).toList();
    final older = _rows.where((n) => n['read'] == true).toList();
    const head = TextStyle(fontWeight: FontWeight.w800, fontSize: 13);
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
          if (fresh.isNotEmpty) const Padding(padding: EdgeInsets.fromLTRB(8, 4, 8, 6), child: Text('New', style: head)),
          for (final n in fresh) _tile(n),
          if (older.isNotEmpty) const Padding(padding: EdgeInsets.fromLTRB(8, 12, 8, 6), child: Text('Earlier', style: head)),
          for (final n in older) _tile(n),
        ]),
      ),
    );
  }
}

// ═══════════════════════════ a person ═══════════════════════════

class CommunityMemberScreen extends StatefulWidget {
  const CommunityMemberScreen({super.key, required this.id});
  final int id;
  @override
  State<CommunityMemberScreen> createState() => _CommunityMemberScreenState();
}

class _CommunityMemberScreenState extends State<CommunityMemberScreen> {
  Map<String, dynamic>? _d;
  String? _error;

  String get _path => '${_base}u/${widget.id}/';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final d = await Api.I.get(_path);
      if (mounted) setState(() => _d = d);
    } on ApiError catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _set(Map<String, dynamic> change) async {
    try {
      final d = await Api.I.post(_path, change);
      HapticFeedback.selectionClick();
      if (mounted) setState(() => _d = d);
    } on ApiError catch (e) {
      if (mounted) _toast(context, e.message, error: true);
    }
  }

  Future<void> _bio() async {
    final ctl = TextEditingController(text: '${_d?['bio'] ?? ''}');
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('About me'),
        content: TextField(
          controller: ctl,
          maxLength: 160,
          maxLines: 2,
          decoration: const InputDecoration(hintText: 'e.g. 3 hotspots in Brikama, happy to help with MikroTik'),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Save')),
        ],
      ),
    );
    if (ok == true) await _set({'bio': ctl.text});
    ctl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final d = _d;
    final cs = Theme.of(context).colorScheme;
    final me = d?['me'] == true;
    final settings = _m(d?['settings']);
    return Scaffold(
      appBar: AppBar(title: Text(me ? 'My community profile' : '${d?['name'] ?? 'Profile'}')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 8, 12, 40), children: [
          if (_error != null) ErrorCard(message: _error!, onRetry: _load),
          if (d == null && _error == null) const SkeletonCard(height: 220),
          if (d != null) ...[
            Container(
              padding: const EdgeInsets.all(18),
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(22),
                gradient: LinearGradient(colors: [hexColor(d['color'] as String?), const Color(0xFF13A3C8)]),
              ),
              child: Column(children: [
                Stack(clipBehavior: Clip.none, children: [
                  CircleAvatar(
                    radius: 38,
                    backgroundColor: Colors.white,
                    child: Text('${d['initials']}', style: TextStyle(fontSize: 26, fontWeight: FontWeight.w900, color: hexColor(d['color'] as String?))),
                  ),
                  Positioned(right: -6, bottom: -6, child: Text('${d['level_emoji']}', style: const TextStyle(fontSize: 28))),
                ]),
                const SizedBox(height: 10),
                Text('${d['name']}', style: const TextStyle(color: Colors.white, fontSize: 20, fontWeight: FontWeight.w900)),
                if ('${d['business'] ?? ''}'.isNotEmpty) Text('${d['business']}', style: const TextStyle(color: Colors.white70)),
                const SizedBox(height: 6),
                Text('${d['level']} · ${d['points']} points', style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800)),
                const SizedBox(height: 8),
                ClipRRect(
                  borderRadius: BorderRadius.circular(99),
                  child: TweenAnimationBuilder<double>(
                    tween: Tween<double>(begin: 0, end: toI(d['pct']).clamp(0, 100) / 100.0),
                    duration: const Duration(milliseconds: 900),
                    curve: Curves.easeOutCubic,
                    builder: (_, v, __) => LinearProgressIndicator(value: v, minHeight: 8, backgroundColor: Colors.white24, color: Colors.white),
                  ),
                ),
                const SizedBox(height: 4),
                Text('${d['next'] ?? ''}'.isEmpty ? 'Top level 🏆' : '${d['to_next']} more to ${d['next']}',
                    style: const TextStyle(color: Colors.white70, fontSize: 12)),
                if ((d['badges'] as List? ?? const []).isNotEmpty) ...[
                  const SizedBox(height: 10),
                  Wrap(spacing: 6, runSpacing: 6, alignment: WrapAlignment.center, children: [
                    for (final b in (d['badges'] as List))
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
                        decoration: BoxDecoration(color: Colors.white24, borderRadius: BorderRadius.circular(99)),
                        child: Text('$b', style: const TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.w700)),
                      ),
                  ]),
                ],
              ]),
            ),
            const SizedBox(height: 12),
            Row(children: [
              for (final s in [
                ['${d['posts']}', 'posts'],
                ['${d['replies']}', 'replies'],
                ['${d['solved']}', 'answers chosen'],
                ['${d['reactions']}', 'reactions'],
              ])
                Expanded(
                  child: Card(
                    child: Padding(
                      padding: const EdgeInsets.symmetric(vertical: 10),
                      child: Column(children: [
                        Text(s[0], style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w900)),
                        Text(s[1], textAlign: TextAlign.center, style: TextStyle(fontSize: 11, color: cs.onSurfaceVariant)),
                      ]),
                    ),
                  ),
                ),
            ]),
            if ('${d['bio'] ?? ''}'.isNotEmpty || me)
              Card(
                child: ListTile(
                  leading: const Icon(Icons.format_quote),
                  title: Text('${d['bio'] ?? ''}'.isEmpty ? 'Say a few words about yourself' : '${d['bio']}'),
                  trailing: me ? const Icon(Icons.edit_outlined) : null,
                  onTap: me ? _bio : null,
                ),
              ),
            if (me)
              Card(
                child: Column(children: [
                  SwitchListTile(
                    title: const Text('Show my business name'),
                    value: settings['show_business'] == true,
                    onChanged: (v) => _set({'show_business': v}),
                  ),
                  SwitchListTile(
                    title: const Text('Replies, mentions and answers'),
                    subtitle: const Text('A notification on this phone'),
                    value: settings['notify_replies'] == true,
                    onChanged: (v) => _set({'notify_replies': v}),
                  ),
                  SwitchListTile(
                    title: const Text('TapTap news'),
                    value: settings['notify_announce'] == true,
                    onChanged: (v) => _set({'notify_announce': v}),
                  ),
                  SwitchListTile(
                    title: const Text('“This week in the community”'),
                    subtitle: const Text('On Mondays, when you have not been by'),
                    value: settings['notify_digest'] == true,
                    onChanged: (v) => _set({'notify_digest': v}),
                  ),
                ]),
              ),
            Padding(
              padding: const EdgeInsets.fromLTRB(4, 14, 4, 8),
              child: Text(me ? 'My latest posts' : 'Latest posts', style: const TextStyle(fontWeight: FontWeight.w800)),
            ),
            if (asMaps(d['recent']).isEmpty) const EmptyNote('No posts yet.'),
            for (final p in asMaps(d['recent']))
              PostCard(key: ValueKey('m${p['id']}'), post: p, emojis: _defaultEmojis, onOpen: () => openCommunityPost(context, toI(p['id']))),
          ],
        ]),
      ),
    );
  }
}

// ═══════════════════════════ reaching the next level ═══════════════════════════

class _LevelUp {
  static const _key = 'local:community-level';

  /// Remember the level this phone last saw; when it went up, celebrate (once).
  static void check(BuildContext context, Map<String, dynamic> me) {
    final now = '${me['level'] ?? ''}';
    if (now.isEmpty) return;
    final before = '${Store.I.peekKey(_key)?['level'] ?? ''}';
    if (before == now) return;
    Store.I.putKey(_key, {'level': now}, announce: false);
    if (before.isEmpty || _levels.indexOf(now) <= _levels.indexOf(before)) return;
    HapticFeedback.heavyImpact();
    showDialog<void>(
      context: context,
      builder: (_) => _LevelUpDialog(emoji: '${me['level_emoji'] ?? '⭐'}', level: now, points: toI(me['points'])),
    );
  }
}

class _LevelUpDialog extends StatefulWidget {
  const _LevelUpDialog({required this.emoji, required this.level, required this.points});
  final String emoji;
  final String level;
  final int points;
  @override
  State<_LevelUpDialog> createState() => _LevelUpDialogState();
}

class _LevelUpDialogState extends State<_LevelUpDialog> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 2600))..forward();
  final _bits = List.generate(36, (i) => _Bit(math.Random(i * 7919)));

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Dialog(
      clipBehavior: Clip.antiAlias,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
      child: Stack(children: [
        Positioned.fill(child: AnimatedBuilder(animation: _c, builder: (_, __) => CustomPaint(painter: _Confetti(_bits, _c.value)))),
        Padding(
          padding: const EdgeInsets.fromLTRB(24, 28, 24, 18),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            ScaleTransition(
              scale: CurvedAnimation(parent: _c, curve: const Interval(0, .45, curve: Curves.elasticOut)),
              child: Text(widget.emoji, style: const TextStyle(fontSize: 72)),
            ),
            const SizedBox(height: 8),
            const Text('Level up!', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w800, letterSpacing: 1.2)),
            const SizedBox(height: 4),
            Text("You're now a ${widget.level}", textAlign: TextAlign.center, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
            const SizedBox(height: 6),
            Text('${widget.points} points from helping other owners. Thank you! 🙏', textAlign: TextAlign.center),
            const SizedBox(height: 16),
            FilledButton(onPressed: () => Navigator.pop(context), child: const Text('Keep helping')),
          ]),
        ),
      ]),
    );
  }
}

class _Bit {
  _Bit(math.Random r)
      : x = r.nextDouble(),
        delay = r.nextDouble() * .35,
        speed = .7 + r.nextDouble() * .6,
        spin = r.nextDouble() * 6,
        size = 5 + r.nextDouble() * 6,
        color = const [Color(0xFF1769E0), Color(0xFFFF6A3D), Color(0xFF16A34A), Color(0xFFCA8A04), Color(0xFFDB2777), Color(0xFF7C3AED)][r.nextInt(6)];
  final double x, delay, speed, spin, size;
  final Color color;
}

class _Confetti extends CustomPainter {
  _Confetti(this.bits, this.t);
  final List<_Bit> bits;
  final double t;
  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint();
    for (final b in bits) {
      final double k = ((t - b.delay) / (1 - b.delay)).clamp(0.0, 1.0).toDouble() * b.speed;
      if (k <= 0) continue;
      final y = -20 + k * (size.height + 40);
      final x = b.x * size.width + math.sin(k * 8 + b.spin) * 14;
      paint.color = b.color.withValues(alpha: (1 - k * .6).clamp(0.0, 1.0).toDouble());
      canvas.save();
      canvas.translate(x, y);
      canvas.rotate(k * b.spin * 3);
      canvas.drawRRect(RRect.fromRectAndRadius(Rect.fromCenter(center: Offset.zero, width: b.size, height: b.size * .55), const Radius.circular(2)), paint);
      canvas.restore();
    }
  }

  @override
  bool shouldRepaint(covariant _Confetti old) => old.t != t;
}

// ═══════════════════════════ on Today ═══════════════════════════

/// TapTap Community on Today: the latest news, lively posts (one that needs an answer stands out), what is new for
/// you — and a button to ask (core/views_mobile_community.home_block).
class CommunityTodayCard extends StatelessWidget {
  const CommunityTodayCard({super.key, required this.block});
  final Map<String, dynamic> block;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final news = _m(block['news']);
    final hot = asMaps(block['hot']);
    final unread = toI(block['unread']);
    return Card(
      clipBehavior: Clip.antiAlias,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        InkWell(
          onTap: () => openCommunity(context),
          child: Container(
            padding: const EdgeInsets.fromLTRB(14, 12, 10, 12),
            decoration: const BoxDecoration(gradient: LinearGradient(colors: [Color(0xFF7C3AED), Color(0xFF1769E0)])),
            child: Row(children: [
              const Text('💬', style: TextStyle(fontSize: 22)),
              const SizedBox(width: 10),
              const Expanded(
                child: Text('TapTap Community', style: TextStyle(color: Colors.white, fontWeight: FontWeight.w900, fontSize: 16)),
              ),
              if (unread > 0)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                  decoration: BoxDecoration(color: const Color(0xFFFF3B30), borderRadius: BorderRadius.circular(99)),
                  child: Text('$unread new for you', style: const TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w800)),
                ),
              const SizedBox(width: 6),
              Text('${block['level_emoji'] ?? ''}', style: const TextStyle(fontSize: 18)),
              const Icon(Icons.chevron_right, color: Colors.white),
            ]),
          ),
        ),
        if (news.isNotEmpty)
          ListTile(
            dense: true,
            leading: const Text('📣', style: TextStyle(fontSize: 20)),
            title: Text('${news['title']}', maxLines: 2, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800)),
            subtitle: Text('TapTap news · ${ago(news['at'])}'),
            onTap: () => openCommunityPost(context, toI(news['id'])),
          ),
        for (final h in hot)
          ListTile(
            dense: true,
            leading: Text('${h['emoji']}', style: const TextStyle(fontSize: 18)),
            title: Text('${h['title']}', maxLines: 1, overflow: TextOverflow.ellipsis),
            trailing: h['kind'] == 'question' && h['solved'] != true
                ? Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    decoration: BoxDecoration(color: const Color(0xFFFFF4DC), borderRadius: BorderRadius.circular(99)),
                    child: const Text('needs an answer', style: TextStyle(color: Color(0xFF8A5A00), fontSize: 11, fontWeight: FontWeight.w800)),
                  )
                : Text(toI(h['replies']) > 0 ? '💬 ${h['replies']}' : '', style: TextStyle(color: cs.onSurfaceVariant, fontSize: 12)),
            onTap: () => openCommunityPost(context, toI(h['id'])),
          ),
        Padding(
          padding: const EdgeInsets.fromLTRB(8, 0, 8, 8),
          child: Row(children: [
            TextButton.icon(onPressed: () => askCommunity(context, space: 'general'), icon: const Icon(Icons.help_outline, size: 18), label: const Text('Ask a question')),
            const Spacer(),
            TextButton(onPressed: () => openCommunity(context), child: const Text('Open the community')),
          ]),
        ),
      ]),
    );
  }
}

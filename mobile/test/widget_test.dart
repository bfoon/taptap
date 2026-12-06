// TapTap app — small checks that run on GitHub with `flutter test` (no phone, no server needed).
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:taptap_app/app/format.dart';
import 'package:taptap_app/app/health.dart';
import 'package:taptap_app/app/state.dart';
import 'package:taptap_app/app/version.dart';
import 'package:taptap_app/calls/call_screen.dart';
import 'package:taptap_app/screens/agents_screen.dart';
import 'package:taptap_app/screens/notifications_screen.dart';
import 'package:taptap_app/screens/router_lines_screen.dart';
import 'package:taptap_app/widgets/attention_band.dart';
import 'package:taptap_app/widgets/common.dart';
import 'package:taptap_app/widgets/push_banner.dart';
import 'package:taptap_app/widgets/voucher_widgets.dart';

void main() {
  group('money', () {
    test('whole amounts have no decimals', () => expect(money(1250, 'D'), 'D1,250'));
    test('cents are kept', () => expect(money(12.5, 'D'), 'D12.50'));
    test('null is zero', () => expect(money(null, 'D'), 'D0'));
    test('compact', () => expect(compactMoney(15300, 'D'), 'D15.3k'));
  });

  group('parsing', () {
    test('numbers from JSON', () {
      expect(toD('12.5'), 12.5);
      expect(toI(7.9), 7);
      expect(toI('x'), 0);
    });
    test('brand colour', () {
      expect(hexColor('#ff6a3d'), const Color(0xFFFF6A3D));
      expect(hexColor('#abc'), const Color(0xFFAABBCC));
      expect(hexColor('nope'), const Color(0xFF1769E0));
    });
    test('day label', () {
      expect(dayLabel(DateTime.now()), 'Today');
      expect(dayLabel(DateTime.now().subtract(const Duration(days: 1))), 'Yesterday');
    });
  });

  testWidgets('a share row shows its title and value', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(body: ShareRow(title: '24 Hours', subtitle: '3 sold', value: 'D75', share: .5)),
    ));
    expect(find.text('24 Hours'), findsOneWidget);
    expect(find.text('D75'), findsOneWidget);
  });

  group('vouchers', () {
    test('time spans', () {
      expect(spanText(0), '0 min');
      expect(spanText(45 * 60), '45 min');
      expect(spanText(7200), '2 h');
      expect(spanText(8100), '2 h 15 min');
      expect(spanText(90000), '1 day 1 h');
      expect(spanText(3 * 86400), '3 days');
    });
    test('JSON lists of objects', () {
      expect(asMaps([
        {'a': 1},
        'x',
        null,
      ]).length, 1);
      expect(asMaps(null), isEmpty);
    });
    test('a moment today', () => expect(whenText(DateTime.now().toIso8601String()), startsWith('today ')));
    test('the line under a voucher', () {
      expect(voucherLine({'state': 'stock', 'created_at': DateTime.now().toIso8601String(), 'holder': 'Musa', 'batch': 'Morning'}),
          'made just now · Musa · Morning');
    });
  });

  testWidgets('a voucher tile shows its code, state and plan', (tester) async {
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: VoucherTile(currency: 'D', v: const {
          'id': 1, 'code': 'KN4F7Q2A', 'state': 'used', 'state_label': 'In use', 'plan': 'Day', 'price': 25, 'serial': '0042', 'holder': 'Shop',
        }),
      ),
    ));
    expect(find.text('KN4F7Q2A'), findsOneWidget);
    expect(find.text('In use'), findsOneWidget);
    expect(find.text('Day · D25 · #0042'), findsOneWidget);
  });

  testWidgets('a batch shows how many are left', (tester) async {
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: BatchSummary(currency: 'D', batch: const {'id': 3, 'name': 'Market day', 'plan': 'Day', 'price': 25, 'count': 20, 'left': 8, 'used': 5}),
      ),
    ));
    expect(find.text('Market day'), findsOneWidget);
    expect(find.text('8 of 20 left'), findsOneWidget);
    expect(find.text('5 used by customers'), findsOneWidget);
  });

  testWidgets('a notification while the app is open pops up and opens on tap', (tester) async {
    var opened = false;
    await tester.pumpWidget(MaterialApp(navigatorKey: navigatorKey, home: const Scaffold(body: SizedBox())));
    PushBanner.show(title: 'Awa reported voucher KN4F7Q2A', body: 'It says wrong code', onTap: () => opened = true);
    await tester.pumpAndSettle();
    expect(find.text('It says wrong code'), findsOneWidget);
    await tester.tap(find.text('It says wrong code'));
    await tester.pump();
    expect(opened, isTrue);
    expect(find.text('It says wrong code'), findsNothing);
  });

  testWidgets('check delivery: each stop shows what was found, and the fix where it stops', (tester) async {
    var fixed = false;
    final road = [
      DeliveryStop('Google accepted a test push')
        ..state = StopState.ok
        ..text = 'Google took it for delivery.',
      DeliveryStop('This phone shows TapTap notifications')
        ..state = StopState.fail
        ..text = 'Pushes arrive, but the phone hides them.'
        ..fixLabel = 'Turn on'
        ..fix = () async => fixed = true,
      DeliveryStop('It also arrives while TapTap is closed')..state = StopState.skipped,
    ];
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: Column(children: [
          for (var i = 0; i < road.length; i++)
            DeliveryStopRow(stop: road[i], last: i == road.length - 1, passed: road[i].state == StopState.ok),
        ]),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.text('Google took it for delivery.'), findsOneWidget);
    expect(find.byIcon(Icons.check), findsOneWidget);
    expect(find.byIcon(Icons.close), findsOneWidget);
    await tester.tap(find.text('Turn on'));
    expect(fixed, isTrue);
  });

  // ── 1.9: calls that do not crash, the app's health, cash from agents ──
  test('the version the app reports is the one in pubspec.yaml', () {
    expect(File('pubspec.yaml').readAsStringSync(), contains('version: $appVersion'));
  });

  test('Android exit reasons in words', () {
    expect(Health.toReason(5), 'crash native');
    expect(Health.toReason(6), 'anr');
    expect(Health.toReason(3), 'low memory');
    expect(Health.toReason(99), 'unknown');
  });

  testWidgets('signal bars name the line', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: Scaffold(body: Center(child: SignalBars(level: 3, detail: '80 ms')))));
    expect(find.text('Good line'), findsOneWidget);
    await tester.pumpWidget(const MaterialApp(home: Scaffold(body: Center(child: SignalBars(level: 1)))));
    expect(find.text('Weak line'), findsOneWidget);
    await tester.pumpAndSettle();
  });

  group('agents', () {
    test('amounts as typed', () {
      expect(parseAmount('1,250'), 1250);
      expect(parseAmount(' D 300.5 '), 300.5);
      expect(parseAmount('1.2.3'), isNull);
      expect(parseAmount(''), isNull);
    });
    test('the line under an agent', () {
      expect(AgentTile.lastLine({'days': null, 'owed': 10}), 'never handed anything in');
      expect(AgentTile.lastLine({'days': 0, 'owed': 10}), 'handed in today');
      expect(AgentTile.lastLine({'days': 3, 'owed': 10}), 'last hand-in 3 days ago');
      expect(AgentTile.initials('Musa Shop'), 'MS');
      expect(AgentTile.initials('awa'), 'A');
    });
  });

  testWidgets('an agent who owes shows the amount and a follow-up flag', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: AgentTile(currency: 'D', a: {
          'id': 4, 'name': 'Musa Shop', 'outstanding': 1250, 'owed': 2000, 'rate': 37.5, 'days': 20, 'slow': true, 'holding': 12,
        }),
      ),
    ));
    expect(find.text('Musa Shop'), findsOneWidget);
    expect(find.text('D1,250'), findsOneWidget);
    expect(find.text('⏰ follow up'), findsOneWidget);
    expect(find.text('last hand-in 20 days ago · 12 vouchers in hand'), findsOneWidget);
  });

  testWidgets('where the money goes, before it is collected', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: AllocationPreview(currency: 'D', p: {
          'rows': [
            {'batch': 'Monday', 'amount': 100, 'after': 0, 'clears': true},
            {'batch': 'Friday', 'amount': 20, 'after': 30, 'clears': false},
          ],
          'general': 0,
          'after': 30,
        }),
      ),
    ));
    expect(find.text('Monday'), findsOneWidget);
    expect(find.text('cleared'), findsOneWidget);
    expect(find.text('D30 left'), findsOneWidget);
    expect(find.text('Still owed after this: D30'), findsOneWidget);
  });

  testWidgets('a receipt shows its number and the balance before and after', (tester) async {
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: ReceiptView(
          currency: 'D',
          fresh: false,
          onDone: () {},
          r: const {
            'id': 1, 'number': 'CRC-20261130-000001', 'amount': 120, 'words': 'one hundred and twenty dalasi',
            'at': '2026-11-30T18:05:00+00:00', 'method_label': 'Wave', 'reference': '', 'by': 'Awa',
            'agent': {'id': 4, 'name': 'Musa Shop', 'phone': '3456789'},
            'allocations': [
              {'batch': 'Monday', 'amount': 100, 'label': 'Collection complete'},
            ],
            'general': 20, 'before': 150, 'after': 30, 'text': 'receipt',
          },
        ),
      ),
    ));
    expect(find.text('CRC-20261130-000001'), findsOneWidget);
    expect(find.text('D150 → D30'), findsOneWidget);
    expect(find.text('D100 · Collection complete'), findsOneWidget);
    expect(find.text('Send to Musa Shop on WhatsApp'), findsOneWidget);
  });

  // ── 1.10: deleting vouchers and batches, calls that stay up ──
  test('a native crash names its library, not the C library that passed it on', () {
    const tomb = 'Abort message: check failed\n/apex/com.android.runtime/lib64/bionic/libc.so\nabort\n'
        '/data/app/~~x/gm.easysolutions.taptap_app/lib/arm64/libjingle_peerconnection_so.so\nwebrtc::PeerConnection::Close';
    expect(Health.nativeWhere(tomb), 'libjingle_peerconnection_so.so');
    expect(Health.nativeWhere('signal 11 in libc.so only'), '');
    expect(Health.nativeWhere(''), '');
  });

  // ── 1.13.1: the Java error behind WebRTC's "jvm.cc line 81" abort ──
  test('a native abort names the Java error the tombstone kept in its log', () {
    const tomb = '-- the error behind it (app log) --\nSystem.err\n'
        'java.lang.IllegalStateException: RtpReceiver has been disposed.\n'
        'at org.webrtc.RtpReceiver.checkRtpReceiverExists(RtpReceiver.java:99)\n'
        'Fatal error in: ../../../../_source/webrtc/src/sdk/android/src/jni/jvm.cc, line 81\n'
        '-- the crash --\nsignaling_threa\n/data/app/~~x/base.apk!libjingle_peerconnection_so.so';
    expect(Health.nativeCause(tomb), 'IllegalStateException: RtpReceiver has been disposed.');
    expect(Health.nativeWhere(tomb), 'libjingle_peerconnection_so.so');
    expect(Health.nativeCause('-- the error behind it (app log) --\nCaused by: java.lang.NullPointerException\n-- the crash --\nx'),
        'NullPointerException');
    expect(Health.nativeCause('Abort message: check failed\nlibc.so'), '');       // an older report: nothing to add
    expect(Health.nativeCause(''), '');
  });

  testWidgets('choosing vouchers: a used one is locked, a chosen one is ticked', (tester) async {
    Widget tile(Map<String, dynamic> v, bool? selected) => MaterialApp(
        home: Scaffold(body: VoucherTile(v: v, currency: 'D', selected: selected, onTap: () {})));
    const row = {'id': 1, 'code': 'ABCD1234', 'plan': 'Day', 'price': 25, 'state': 'stock', 'state_label': 'In stock'};
    await tester.pumpWidget(tile({...row, 'deletable': true}, true));
    expect(tester.widget<Checkbox>(find.byType(Checkbox)).value, isTrue);
    await tester.pumpWidget(tile({...row, 'deletable': false, 'state': 'used', 'state_label': 'Used'}, false));
    expect(find.byType(Checkbox), findsNothing);
    expect(find.byIcon(Icons.lock_outline), findsOneWidget);
    await tester.pumpWidget(tile({...row, 'deletable': true}, null));      // not choosing: the plain row
    expect(find.byType(Checkbox), findsNothing);
    expect(find.byIcon(Icons.chevron_right), findsOneWidget);
  });

  testWidgets('a big delete needs the button held, not tapped', (tester) async {
    var done = 0;
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(body: Center(child: HoldToConfirm(label: 'Hold to move 40 to the bin', color: Colors.red, onConfirmed: () => done++))),
    ));
    await tester.tap(find.text('Hold to move 40 to the bin'));
    await tester.pumpAndSettle();
    expect(done, 0);                                    // a tap does nothing
    final g = await tester.startGesture(tester.getCenter(find.text('Hold to move 40 to the bin')));
    for (var i = 0; i < 14; i++) {
      await tester.pump(const Duration(milliseconds: 100));   // held for 1.4 s, frame by frame
    }
    await g.up();
    await tester.pumpAndSettle();
    expect(done, 1);
  });

  group('internet lines', () {
    test('speeds as people read them', () {
      expect(mbpsText(null), '–');
      expect(mbpsText(3.14159), '3.1');
      expect(mbpsText(42.6), '43');
      expect(mbpsText('8'), '8.0');
    });
  });

  testWidgets('a line shows its speed now, its test and why it cannot be main', (tester) async {
    var tests = 0, mains = 0;
    Widget tile(Map<String, dynamic> line) => MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: LineSpeedTile(
                line: line,
                color: Colors.blue,
                history: const [1, 4, 2, 8],
                canChooseMain: true,
                onTest: () => tests++,
                onMain: () => mains++,
              ),
            ),
          ),
        );
    final slow = {
      'interface': 'ether5', 'label': 'QCell', 'up': true, 'role': 'backup', 'rx_mbps': 1.5, 'tx_mbps': 0.2, 'capacity': 4,
      'test': {'mbps': 4, 'ms': 80, 'loss': 0, 'ago': '2 h ago'},
      'verdict': {'state': 'slow', 'can_main': false, 'text': 'QCell does 4.0 Mbit/s; Starlink does 60 Mbit/s — 15.0× more.'},
    };
    await tester.pumpWidget(tile(slow));
    expect(find.text('BACKUP'), findsOneWidget);
    expect(find.text('1.5'), findsOneWidget);
    expect(find.text('4.0 Mbit/s tested'), findsOneWidget);
    expect(find.textContaining('15.0× more'), findsOneWidget);
    expect(find.text('38% of its 4.0 Mbit/s in use'), findsOneWidget);
    await tester.tap(find.text('Test'));
    expect(tests, 1);
    expect(find.text('Make main'), findsOneWidget);                     // shown, the server says why it cannot
    final untested = {
      'interface': 'ether3', 'label': 'Africell', 'up': true, 'role': 'spare', 'rx_mbps': 0, 'tx_mbps': 0,
      'verdict': {'state': 'untested', 'can_main': false, 'text': 'Africell has not been tested yet.'},
    };
    await tester.pumpWidget(tile(untested));
    expect(find.text('Test & make main'), findsOneWidget);
    await tester.tap(find.text('Test & make main'));
    expect(mains, 1);
    final main = {...slow, 'role': 'main', 'carrying': true};
    await tester.pumpWidget(tile(main));
    expect(find.text('MAIN'), findsOneWidget);
    expect(find.text('Make main'), findsNothing);                        // it already carries everyone
  });

  testWidgets('advice has its one action', (tester) async {
    var done = 0;
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: AdviceTile(
          item: const {'tone': 'warn', 'icon': 'speed', 'title': 'QCell is 3× faster than your main line', 'text': 'Make QCell the main line.',
                       'action': {'kind': 'main', 'interface': 'ether5', 'label': 'Make QCell main'}},
          onAction: () => done++,
        ),
      ),
    ));
    expect(find.text('QCell is 3× faster than your main line'), findsOneWidget);
    await tester.tap(find.text('Make QCell main'));
    expect(done, 1);
  });

  testWidgets('the road shows each hop as measured', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: RoadStrip(
          phoneMs: 120,
          reach: {'ok': true, 'api_ms': 45, 'mbps': 18.2},
          routerName: 'Kerr',
          carrying: {'label': 'Starlink', 'test': {'mbps': 60}},
        ),
      ),
    ));
    expect(find.text('120 ms'), findsOneWidget);
    expect(find.text('45 ms · 18 Mbit/s'), findsOneWidget);
    expect(find.text('60 Mbit/s'), findsOneWidget);
  });

  testWidgets('a router that is down gets a band with what to check', (tester) async {
    var opened = 0;
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: AttentionBand(
          item: const {
            'kind': 'router_down', 'level': 'danger', 'router_id': 3, 'title': 'Beach is offline',
            'text': 'TapTap cannot reach it for 25 min. Customers on it cannot log in or buy.',
            'advice': ['Check that it has power (lights on).', 'Then its internet line.'],
          },
          onOpen: () => opened++,
        ),
      ),
    ));
    expect(find.text('Beach is offline'), findsOneWidget);
    expect(find.text('→ Check that it has power (lights on).'), findsOneWidget);
    await tester.tap(find.byIcon(Icons.expand_more));
    await tester.pump();
    expect(find.text('What to check'), findsOneWidget);
    expect(find.text('Then its internet line.'), findsOneWidget);
    await tester.tap(find.text('Beach is offline'));
    expect(opened, 1);
  });
}

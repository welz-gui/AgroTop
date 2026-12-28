import 'dart:convert';

import 'package:agrotop_mobile/api_client.dart';
import 'package:agrotop_mobile/app_colors.dart';
import 'package:agrotop_mobile/models.dart';
import 'package:agrotop_mobile/offline_queue.dart';
import 'package:agrotop_mobile/screens/animal_revision_cards.dart';
import 'package:agrotop_mobile/screens/animals_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

class _TokenStore implements TokenStore {
  _TokenStore(this.papel);

  final String papel;

  @override
  Future<void> clear() async {}

  @override
  Future<StoredTokens?> read() async {
    final payload = base64Url
        .encode(utf8.encode(jsonEncode({'role': papel, 'name': 'João'})))
        .replaceAll('=', '');
    return StoredTokens(accessToken: 'h.$payload.s', refreshToken: 'r');
  }

  @override
  Future<void> write(StoredTokens tokens) async {}
}

class _Api extends ApiClient {
  _Api(String papel) : super(tokenStore: _TokenStore(papel));

  int consultasDeAlerta = 0;

  @override
  Future<List<AnimalSummary>> listAnimals({
    int skip = 0,
    int limit = 50,
    String status = 'ativo',
    String? q,
  }) async => const [];

  @override
  Future<List<PendingFeeding>> listPendingFeedings() async => const [];

  @override
  Future<OperationalAlerts> getOperationalAlerts() async {
    consultasDeAlerta++;
    return const OperationalAlerts(
      sumidos: [],
      carencia: [],
      prontosParaAbate: [],
      estoqueBaixo: [],
      baixoDesempenho: [],
    );
  }

  @override
  Future<List<WeighingRecord>> listAnimalWeighings(
    String animalId, {
    int limite = 10,
  }) async => const [
    WeighingRecord(
      id: 5,
      data: '2026-12-01',
      peso: 400,
      method: 'balanca',
      revisavel: true,
    ),
  ];

  @override
  Future<List<MovementRecord>> listAnimalMovements(
    String animalId, {
    int limite = 10,
  }) async => const [];
}

const _escritorio = [
  'open-dashboard-resumo',
  'open-perimeter-gps',
  'open-create-lote',
  'open-reports',
  'open-alerts',
];
const _campo = [
  'open-devices',
  'open-stock',
  'open-brucelose',
  'open-feeding',
  'open-csv-import',
  'sync-queue-button',
];

void main() {
  for (final papel in ['operator', 'admin']) {
    final admin = papel == 'admin';

    testWidgets('$papel: o menu mostra ${admin ? 'tudo' : 'só o campo'}', (
      tester,
    ) async {
      tester.view.physicalSize = const Size(1080, 3000);
      addTearDown(tester.view.resetPhysicalSize);
      final api = _Api(papel);
      await api.restoreSession();
      await tester.pumpWidget(
        MaterialApp(
          theme: AppThemes.light,
          home: AnimalsPage(
            api: api,
            themeMode: ThemeMode.light,
            onThemeChanged: (_) {},
            onUnauthorized: () {},
            offlineQueue: OfflineQueue(storage: MemoryQueueStorage()),
          ),
        ),
      );
      await tester.pumpAndSettle();
      tester.state<ScaffoldState>(find.byType(Scaffold).first).openDrawer();
      await tester.pumpAndSettle();

      for (final chave in _campo) {
        expect(find.byKey(ValueKey(chave)), findsOneWidget, reason: chave);
      }
      for (final chave in _escritorio) {
        expect(
          find.byKey(ValueKey(chave)),
          admin ? findsOneWidget : findsNothing,
          reason: chave,
        );
      }
      expect(api.consultasDeAlerta, admin ? 1 : 0);
    });

    testWidgets('$papel: ${admin ? 'corrige' : 'não corrige'} pesagem', (
      tester,
    ) async {
      final api = _Api(papel);
      await api.restoreSession();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AnimalRevisionCards(
              api: api,
              animalId: 'BR0001',
              onUnauthorized: () {},
              onChanged: () {},
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('Pesagens recentes'), findsOneWidget);
      expect(
        find.byKey(const ValueKey('correct-weighing-5')),
        admin ? findsOneWidget : findsNothing,
      );
    });
  }
}

// Registro recusado pelo servidor não some: fica no aparelho, com o motivo, até a pessoa tentar de
// novo ou descartar.
import 'dart:convert';
import 'dart:io';

import 'package:agrotop_mobile/api_client.dart';
import 'package:agrotop_mobile/offline_queue.dart';
import 'package:agrotop_mobile/screens/animals_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

class _TokenStore implements TokenStore {
  const _TokenStore();
  @override
  Future<void> clear() async {}
  @override
  Future<StoredTokens?> read() async => const StoredTokens(accessToken: 'a', refreshToken: 'r');
  @override
  Future<void> write(StoredTokens tokens) async {}
}

http.Response _json(Object corpo, [int status = 200]) => http.Response(
  jsonEncode(corpo),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

void main() {
  late bool recusar;
  late List<http.Request> envios;
  late OfflineQueue fila;

  setUp(() {
    recusar = true;
    envios = [];
    fila = OfflineQueue(storage: MemoryQueueStorage());
    SharedPreferences.setMockInitialValues({});
  });

  ApiClient api() => ApiClient(
    tokenStore: const _TokenStore(),
    baseUrl: 'http://mock.local',
    httpClient: MockClient((pedido) async {
      if (pedido.method == 'GET') return _json([]);
      envios.add(pedido);
      if (pedido.url.path == '/animais/movimentar') {
        return _json({
          'movidos': ['BR1'],
          'ja_no_destino': [],
          'erros': ['BR9'],
        });
      }
      if (recusar) return _json({'detail': 'Animal inativo'}, 422);
      return _json({
        'status': 'success',
        'message': 'ok',
        'animal_id': 'BR1',
        'peso': 400.0,
        'data': '2027-01-15',
      }, 201);
    }),
  );

  Future<void> pesar() => fila.enqueueWeighing(animalId: 'BR1', peso: 400, data: '2027-01-15');

  test('recusa na sincronização fica guardada com o motivo e não é reenviada sozinha', () async {
    await pesar();

    final relatorio = await fila.sync(api());

    expect(relatorio.rejeitados.single.reason, 'Animal inativo');
    expect(await fila.countPending(), 0);
    final recusado = (await fila.getRecusados()).single;
    expect(recusado.motivoRecusa, 'Animal inativo');
    expect(recusado.payload['peso'], 400);

    await fila.sync(api());
    expect(envios, hasLength(1));
  });

  test('tentar de novo reenvia com a mesma chave e, aceito, sai da fila', () async {
    await pesar();
    await fila.sync(api());
    recusar = false;

    await fila.reabrir((await fila.getRecusados()).single.id!);
    final relatorio = await fila.sync(api());

    expect(relatorio.sincronizados, hasLength(1));
    expect(envios[1].headers['Idempotency-Key'], envios[0].headers['Idempotency-Key']);
    expect(await fila.getRecusados(), isEmpty);
    expect(await fila.countPending(), 0);
  });

  test('movimentação com animal não encontrado fica para revisar', () async {
    await fila.enqueueMovement(animalIds: ['BR1', 'BR9'], toLoteId: 'P02', movementDate: '2027-01-15');

    final relatorio = await fila.sync(api());

    expect(relatorio.sincronizados, isEmpty);
    expect(relatorio.rejeitados.single.reason, contains('BR9'));
    expect((await fila.getRecusados()).single.motivoRecusa, contains('BR9'));
  });

  test('recusa que chega depois de a tela ser fechada não se perde', () async {
    await expectLater(
      fila.enviarGuardando(
        'chave-1',
        naTela: () => false,
        guardar: () => fila.enqueueWeighing(
          animalId: 'BR1',
          peso: 400,
          data: '2027-01-15',
          clientUuid: 'chave-1',
        ),
        enviar: () async => throw const ApiException('Animal inativo', statusCode: 422),
      ),
      throwsA(isA<ApiException>()),
    );

    expect((await fila.getRecusados()).single.motivoRecusa, 'Animal inativo');
  });

  test('banco da versão anterior ganha a coluna sem perder a fila', () async {
    sqfliteFfiInit();
    final pasta = Directory.systemTemp.createTempSync('fila_v1');
    addTearDown(() => pasta.deleteSync(recursive: true));
    final caminho = '${pasta.path}/fila.db';

    final antigo = await databaseFactoryFfi.openDatabase(
      caminho,
      options: OpenDatabaseOptions(
        version: 1,
        onCreate: (db, _) => db.execute('''
          CREATE TABLE fila_pendente (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_uuid TEXT NOT NULL UNIQUE,
            endpoint TEXT NOT NULL,
            metodo TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            criado_em TEXT NOT NULL,
            tentativas INTEGER NOT NULL DEFAULT 0,
            ultimo_erro TEXT
          )
        '''),
      ),
    );
    await OfflineQueue(databaseOpener: () async => antigo)
        .enqueueWeighing(animalId: 'BR1', peso: 400, data: '2027-01-15');
    await antigo.close();

    final novo = await databaseFactoryFfi.openDatabase(caminho, options: SqfliteQueueStorage.opcoes);
    addTearDown(novo.close);
    final atualizada = OfflineQueue(databaseOpener: () async => novo);

    expect(await atualizada.countPending(), 1);
    await atualizada.sync(api());
    expect((await atualizada.getRecusados()).single.motivoRecusa, 'Animal inativo');
  });

  Future<void> abrirTela(WidgetTester tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(
        home: AnimalsPage(
          api: api(),
          themeMode: ThemeMode.light,
          onThemeChanged: (_) {},
          onUnauthorized: () {},
          offlineQueue: fila,
        ),
      ),
    );
    await tester.pumpAndSettle();
  }

  Future<void> abrirFila(WidgetTester tester) async {
    await tester.tap(find.byTooltip('Open navigation menu'));
    await tester.pumpAndSettle();
    final botao = find.byKey(const ValueKey('sync-queue-button'));
    await tester.ensureVisible(botao);
    await tester.tap(botao);
    await tester.pumpAndSettle();
  }

  testWidgets('a fila mostra o recusado em outra visita e só descarta com confirmação', (tester) async {
    await pesar();
    await fila.sync(api()); // a recusa aconteceu antes; a tela é aberta depois
    await abrirTela(tester);
    await abrirFila(tester);

    expect(find.text('Rejeitados pelo servidor (1)'), findsOneWidget);
    expect(find.textContaining('Animal inativo'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('descartar-recusado-1')));
    await tester.pumpAndSettle();
    expect(await fila.getRecusados(), hasLength(1), reason: 'ainda falta confirmar');
    await tester.tap(find.byKey(const ValueKey('confirmar-descarte')));
    await tester.pumpAndSettle();

    expect(await fila.getRecusados(), isEmpty);
    expect(find.text('Rejeitados pelo servidor (0)'), findsOneWidget);
  });

  testWidgets('tentar de novo pela tela envia o registro', (tester) async {
    await pesar();
    await fila.sync(api());
    await abrirTela(tester);
    await abrirFila(tester);
    recusar = false;

    await tester.tap(find.byKey(const ValueKey('tentar-recusado-1')));
    await tester.pumpAndSettle();

    expect(envios, hasLength(2));
    expect(find.text('Sincronizados com sucesso (1)'), findsOneWidget);
    expect(await fila.getRecusados(), isEmpty);
  });

  testWidgets('sincronização automática avisa da recusa e o menu conta o item', (tester) async {
    await pesar();
    await abrirTela(tester);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();

    expect(find.textContaining('recusado'), findsOneWidget);
    await tester.tap(find.text('Revisar'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Animal inativo'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('close-sync-report')));
    await tester.pumpAndSettle();

    await tester.tap(find.byTooltip('Open navigation menu'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('pending-queue-badge')), findsOneWidget);
  });
}

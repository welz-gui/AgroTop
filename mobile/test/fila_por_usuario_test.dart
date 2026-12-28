// Duas pessoas no mesmo aparelho: o registro de cada uma só sai com o login dela, senão o servidor
// grava a autoria errada.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:agrotop_mobile/api_client.dart';
import 'package:agrotop_mobile/app.dart';
import 'package:agrotop_mobile/offline_queue.dart';
import 'package:agrotop_mobile/screens/animals_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

const _ids = {'ana': '1', 'beto': '2'};

String _acesso(String login) {
  final claims = {'sub': _ids[login], 'username': login, 'role': 'operator'};
  return 'h.${base64Url.encode(utf8.encode(jsonEncode(claims)))}.s';
}

String _loginDe(http.Request pedido) {
  final payload = pedido.headers['Authorization']!.split('.')[1];
  final claims = jsonDecode(utf8.decode(base64Url.decode(base64Url.normalize(payload))));
  return (claims as Map)['username'] as String;
}

class _TokenStore implements TokenStore {
  StoredTokens? atual;
  @override
  Future<void> clear() async => atual = null;
  @override
  Future<StoredTokens?> read() async => atual;
  @override
  Future<void> write(StoredTokens tokens) async => atual = tokens;
}

http.Response _json(Object corpo, [int status = 200]) => http.Response(
  jsonEncode(corpo),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

void main() {
  late _TokenStore tokens;
  late ApiClient api;
  late OfflineQueue fila;
  late List<String> enviadosPor;
  late bool acessoVencido;
  Completer<void>? segurarRenovacao;
  Future<void> Function()? duranteEnvio;

  setUp(() {
    tokens = _TokenStore();
    enviadosPor = [];
    acessoVencido = false;
    segurarRenovacao = null;
    duranteEnvio = null;
    SharedPreferences.setMockInitialValues({});
    api = ApiClient(
      tokenStore: tokens,
      baseUrl: 'http://mock.local',
      httpClient: MockClient((pedido) async {
        switch (pedido.url.path) {
          case '/auth/login':
            final login = (jsonDecode(pedido.body) as Map)['username'] as String;
            return _json({
              'access_token': _acesso(login),
              'refresh_token': 'r-$login',
              'user': {
                'id': int.parse(_ids[login]!),
                'username': login,
                'name': login,
                'role': 'operator',
              },
            });
          case '/auth/refresh':
            await segurarRenovacao?.future;
            return _json({'access_token': _acesso('ana')});
          case '/auth/logout':
            return _json({});
        }
        if (pedido.method == 'GET') return acessoVencido ? _json({}, 401) : _json([]);
        enviadosPor.add(_loginDe(pedido));
        await duranteEnvio?.call();
        return _json({
          'status': 'success',
          'message': 'ok',
          'animal_id': 'BR1',
          'peso': 400.0,
          'data': '2027-01-15',
        }, 201);
      }),
    );
    fila = OfflineQueue(storage: MemoryQueueStorage(), usuario: () => api.usuario);
  });

  Future<void> entrar(String login) => api.login(login, 'x');
  Future<void> pesar() => fila.enqueueWeighing(animalId: 'BR1', peso: 400, data: '2027-01-15');

  test('o registro de quem saiu não vai com o login de quem entrou', () async {
    await entrar('ana');
    await pesar();
    await api.logout();

    await entrar('beto');
    await fila.sync(api);
    expect(enviadosPor, isEmpty);
    expect(await fila.countPending(), 0, reason: 'não é do Beto');
    expect(await fila.deOutros(), {'ana': 1});

    await entrar('ana');
    await fila.sync(api);
    expect(enviadosPor, ['ana']);
    expect(await fila.deOutros(), isEmpty);
  });

  test('recusado de uma pessoa não aparece para a outra', () async {
    await entrar('ana');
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
    expect(await fila.getRecusados(), hasLength(1));

    await entrar('beto');
    expect(await fila.getRecusados(), isEmpty);
    expect(await fila.deOutros(), {'ana': 1});
  });

  test('a sessão cai e o registro seguinte ainda é da mesma pessoa', () async {
    await entrar('ana');
    acessoVencido = true;
    await expectLater(api.listAnimals(), throwsA(isA<ApiException>()));
    expect(tokens.atual, isNull);
    await pesar();

    await entrar('beto');
    expect(await fila.countPending(), 0);
    expect(await fila.deOutros(), {'ana': 1});
  });

  test('app reaberto com a sessão guardada reconhece os registros da pessoa', () async {
    await entrar('ana');
    await pesar();

    final reaberto = ApiClient(tokenStore: tokens, baseUrl: 'http://mock.local');
    expect(await reaberto.restoreSession(), isTrue);
    expect(reaberto.usuario, api.usuario);
  });

  test('troca de pessoa no meio da sincronização para o envio', () async {
    await entrar('ana');
    await pesar();
    await pesar();
    duranteEnvio = () => entrar('beto');

    await fila.sync(api);

    expect(enviadosPor, ['ana']);
    expect(await fila.deOutros(), {'ana': 1});
  });

  test('renovação que termina depois da troca não substitui a sessão nova', () async {
    await entrar('ana');
    acessoVencido = true;
    segurarRenovacao = Completer<void>();
    final pedidoAntigo = expectLater(api.listAnimals(), throwsA(isA<ApiException>()));
    await pumpEventQueue();

    await entrar('beto');
    segurarRenovacao!.complete();
    await pedidoAntigo;

    expect(api.usuario?.nome, 'beto');
    expect(tokens.atual?.refreshToken, 'r-beto');
  });

  test('banco da versão 2 ganha o dono sem perder a fila; item antigo vai com quem entrar', () async {
    sqfliteFfiInit();
    final pasta = Directory.systemTemp.createTempSync('fila_v2');
    addTearDown(() => pasta.deleteSync(recursive: true));
    final caminho = '${pasta.path}/fila.db';
    final antigo = await databaseFactoryFfi.openDatabase(
      caminho,
      options: OpenDatabaseOptions(
        version: 2,
        onCreate: (db, _) => db.execute('''
          CREATE TABLE fila_pendente (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_uuid TEXT NOT NULL UNIQUE,
            endpoint TEXT NOT NULL,
            metodo TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            criado_em TEXT NOT NULL,
            tentativas INTEGER NOT NULL DEFAULT 0,
            ultimo_erro TEXT,
            motivo_recusa TEXT
          )
        '''),
      ),
    );
    await OfflineQueue(
      databaseOpener: () async => antigo,
    ).enqueueWeighing(animalId: 'BR1', peso: 400, data: '2027-01-15');
    await antigo.close();

    final novo = await databaseFactoryFfi.openDatabase(caminho, options: SqfliteQueueStorage.opcoes);
    addTearDown(novo.close);
    fila = OfflineQueue(databaseOpener: () async => novo, usuario: () => api.usuario);
    await entrar('ana');
    await pesar();
    await entrar('beto');

    expect(await fila.countPending(), 1, reason: 'só o antigo, sem dono');
    expect(await fila.deOutros(), {'ana': 1});
  });

  Future<void> abrirMenu(WidgetTester tester, {VoidCallback? aoSair}) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(
        home: AnimalsPage(
          api: api,
          themeMode: ThemeMode.light,
          onThemeChanged: (_) {},
          onUnauthorized: aoSair ?? () {},
          offlineQueue: fila,
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Open navigation menu'));
    await tester.pumpAndSettle();
  }

  testWidgets('a fila mostra que há registros de outra pessoa no aparelho', (tester) async {
    await entrar('ana');
    await pesar();
    await entrar('beto');
    await abrirMenu(tester);
    final botao = find.byKey(const ValueKey('sync-queue-button'));
    await tester.ensureVisible(botao);
    await tester.tap(botao);
    await tester.pumpAndSettle();

    expect(find.textContaining('ana: 1 registro(s)'), findsOneWidget);
    expect(find.text('Ainda pendentes (0)'), findsOneWidget);
    expect(enviadosPor, isEmpty);
  });

  testWidgets('sair com registros não enviados pede confirmação e não os apaga', (tester) async {
    await entrar('ana');
    await pesar();
    var saiu = false;
    await abrirMenu(tester, aoSair: () => saiu = true);

    await tester.ensureVisible(find.text('Sair'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Sair'));
    await tester.pumpAndSettle();
    expect(saiu, isFalse);
    expect(find.text('Sair com registros não enviados?'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('confirmar-saida')));
    await tester.pumpAndSettle();
    expect(saiu, isTrue);
    expect(await fila.countPending(), 1);
  });

  testWidgets('o app monta a fila já sabendo quem está usando', (tester) async {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
    final pasta = Directory.systemTemp.createTempSync('fila_app');
    addTearDown(() {
      try {
        pasta.deleteSync(recursive: true);
      } on FileSystemException {
        // No Windows o banco ainda aberto segura o arquivo; a pasta é temporária.
      }
    });
    await tester.runAsync(() async {
      await databaseFactory.setDatabasesPath(pasta.path);
      await entrar('ana');
    });
    await tester.pumpWidget(
      AgroTopApp(preferences: await SharedPreferences.getInstance(), apiClient: api),
    );
    await tester.pump();
    await tester.pump();
    final doApp = tester.widget<AnimalsPage>(find.byType(AnimalsPage)).offlineQueue!;

    await tester.runAsync(() async {
      await doApp.enqueueWeighing(animalId: 'BR1', peso: 400, data: '2027-01-15');
      await entrar('beto');
      expect(await doApp.deOutros(), {'ana': 1});
    });
  });
}

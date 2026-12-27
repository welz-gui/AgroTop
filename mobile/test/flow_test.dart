import 'dart:convert';
import 'dart:typed_data';

import 'package:agrotop_mobile/api_client.dart';
import 'package:agrotop_mobile/app.dart';
import 'package:agrotop_mobile/screens/animal_photo_section.dart';
import 'package:agrotop_mobile/screens/animals_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:image/image.dart' as image_lib;
import 'package:shared_preferences/shared_preferences.dart';

class MemoryTokenStore implements TokenStore {
  StoredTokens? tokens;

  @override
  Future<void> clear() async => tokens = null;

  @override
  Future<StoredTokens?> read() async => tokens;

  @override
  Future<void> write(StoredTokens value) async => tokens = value;
}

http.Response _json(Object body, {int status = 200}) => http.Response(
  jsonEncode(body),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

Map<String, dynamic> _alertsResponse({required bool empty}) {
  if (empty) {
    return {
      'sumidos': [],
      'carencia': [],
      'prontos_para_abate': [],
      'estoque_baixo': [],
      'baixo_desempenho': [],
    };
  }
  return {
    'sumidos': [
      {
        'animal_id': 'BR0099',
        'breed': 'Nelore',
        'lote_id': 'P01',
        'peso_atual': 401.2,
        'dias_sem_pesagem': 38,
      },
    ],
    'carencia': [
      {
        'animal_id': 'BR0098',
        'breed': 'Angus',
        'carencia_ate': '2026-09-19',
        'dias_restantes': 19,
      },
    ],
    'prontos_para_abate': [
      {
        'animal_id': 'BR0097',
        'breed': 'Nelore',
        'peso_atual': 510.0,
        'peso_alvo': 500.0,
        'arrobas': 17.68,
      },
    ],
    'estoque_baixo': [
      {
        'insumo_id': 8,
        'nome': 'Sal mineral',
        'estoque_atual': 5.0,
        'estoque_minimo': 10.0,
        'unidade': 'kg',
      },
    ],
    'baixo_desempenho': [
      {
        'animal_id': 'BR0096',
        'breed': 'Brahman',
        'lote_id': 'P02',
        'peso_atual': 355.0,
        'gmd': 0.31,
        'meta_gmd': 0.5,
      },
    ],
  };
}

ApiClient _carenciaApi() => ApiClient(
  tokenStore: MemoryTokenStore()
    ..tokens = const StoredTokens(
      accessToken: 'access-live',
      refreshToken: 'refresh-valid',
    ),
  baseUrl: 'http://mock.local',
  httpClient: MockClient((request) async {
    if (request.method == 'GET' && request.url.path == '/animais/BR0001') {
      return _json({
        'id': 'BR0001',
        'breed': 'Nelore',
        'sex': 'M',
        'birth_date': '2024-03-10',
        'entry_weight': 278.2,
        'current_weight': 382.4,
        'target_weight': 500.0,
        'status': 'ativo',
        'lote_id': 'P01',
        'lot_name': 'Piquete Central',
        'animal_uuid': '123e4567-e89b-12d3-a456-426614174000',
      });
    }
    if (request.method == 'GET' &&
        request.url.path == '/animais/BR0001/medicamentos') {
      return _json({
        'carencia_ate': '2026-09-30',
        'aplicacoes': <Map<String, dynamic>>[],
      });
    }
    return _json({'detail': 'Não encontrado'}, status: 404);
  }),
);

Uint8List _testPhoto() {
  final photo = image_lib.Image(width: 1200, height: 800);
  for (var y = 0; y < photo.height; y++) {
    for (var x = 0; x < photo.width; x++) {
      photo.setPixelRgb(x, y, x % 256, y % 256, (x + y) % 256);
    }
  }
  return Uint8List.fromList(image_lib.encodePng(photo, level: 0));
}

Uint8List _jpegFromMultipart(Uint8List body) {
  var start = -1;
  var end = -1;
  for (var index = 0; index < body.length - 1; index++) {
    if (start < 0 && body[index] == 0xff && body[index + 1] == 0xd8) {
      start = index;
    }
    if (body[index] == 0xff && body[index + 1] == 0xd9) {
      end = index + 2;
    }
  }
  if (start < 0 || end <= start) throw StateError('JPEG ausente no multipart');
  return Uint8List.fromList(body.sublist(start, end));
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets(
    'fluxo de telas cobre login, refresh, lista, ficha, pesagem e sanidade',
    (tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      var currentWeight = 382.4;
      var refreshRequests = 0;
      var weighingRequests = 0;
      var movementRequests = 0;
      var medicationRequests = 0;
      var protocolosRequests = 0;
      var alertsRequests = 0;
      String? carenciaAte;
      final aplicacoes = <Map<String, dynamic>>[];
      var currentLote = 'P01';

      final client = MockClient((request) async {
        if (request.method == 'POST' && request.url.path == '/auth/login') {
          expect(jsonDecode(request.body), {
            'username': 'admin',
            'password': 'senha-segura',
          });
          return _json({
            'access_token': 'access-expired',
            'token_type': 'bearer',
            'expires_in': 900,
            'refresh_token': 'refresh-valid',
            'user': {
              'id': 1,
              'username': 'admin',
              'name': 'Administrador',
              'role': 'admin',
            },
          });
        }
        if (request.method == 'POST' && request.url.path == '/auth/refresh') {
          refreshRequests++;
          expect(jsonDecode(request.body), {'refresh_token': 'refresh-valid'});
          return _json({
            'access_token': 'access-live',
            'token_type': 'bearer',
            'expires_in': 900,
          });
        }
        if (request.headers['authorization'] != 'Bearer access-live') {
          return _json({'detail': 'Token inválido ou expirado'}, status: 401);
        }
        final animal = {
          'id': 'BR0001',
          'breed': 'Nelore',
          'sex': 'M',
          'birth_date': '2024-03-10',
          'entry_weight': 278.2,
          'current_weight': currentWeight,
          'target_weight': 500.0,
          'status': 'ativo',
          'lote_id': currentLote,
          'lot_name': currentLote == 'P01'
              ? 'Piquete Central'
              : 'Piquete Norte',
          'animal_uuid': '123e4567-e89b-12d3-a456-426614174000',
        };
        if (request.method == 'GET' && request.url.path == '/animais') {
          expect(request.url.queryParameters['skip'], '0');
          expect(request.url.queryParameters['limit'], '50');
          expect(request.url.queryParameters['status'], 'ativo');
          if (request.url.queryParameters.containsKey('q')) {
            expect(request.url.queryParameters['q'], 'BR0001');
          }
          return _json([animal]);
        }
        if (request.method == 'GET' && request.url.path == '/trato/pendentes') {
          return _json([]);
        }
        if (request.method == 'GET' && request.url.path == '/alertas') {
          alertsRequests++;
          return _json(_alertsResponse(empty: alertsRequests >= 3));
        }
        if (request.method == 'GET' && request.url.path == '/animais/BR0001') {
          return _json({
            ...animal,
            'entry_date': '2026-01-10',
            'fornecedor_id': 7,
            'fornecedor_name': 'Fazenda Boa Vista',
            'gmd_recent_kg_day': 0.742,
            'gmd_total_kg_day': 0.513,
          });
        }
        if (request.method == 'GET' &&
            request.url.path == '/animais/BR0001/medicamentos') {
          return _json({'carencia_ate': carenciaAte, 'aplicacoes': aplicacoes});
        }
        if (request.method == 'GET' && request.url.path == '/protocolos') {
          protocolosRequests++;
          expect(request.url.queryParameters['animal_id'], 'BR0001');
          return _json([
            {
              'id': 1,
              'nome': 'Ivermectina 1%',
              'via': 'Subcutânea',
              'carencia_dias': 28,
              'unidade_dose': 'ml',
              'dose_sugerida': 7.6,
            },
            {
              'id': 2,
              'nome': 'Vacina Aftosa',
              'via': 'Subcutânea',
              'carencia_dias': 0,
              'unidade_dose': 'ml',
              'dose_sugerida': 2.0,
            },
          ]);
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/BR0001/medicamentos') {
          medicationRequests++;
          final body = jsonDecode(request.body) as Map<String, dynamic>;
          expect(body['medicamento'], 'Ivermectina 1%');
          expect(body['dose'], 8.0);
          expect(body['unidade'], 'ml');
          expect(body['via'], 'Subcutânea');
          expect(body['carencia_dias'], 28);
          expect(body['data'], '2026-08-22');
          expect(body['protocolo_id'], 1);
          carenciaAte = '2026-09-19';
          aplicacoes.insert(0, {
            'medicamento': body['medicamento'],
            'dose': body['dose'],
            'unidade': body['unidade'],
            'via': body['via'],
            'carencia_dias': body['carencia_dias'],
            'data': body['data'],
            'protocolo_id': body['protocolo_id'],
            // O servidor guarda o piquete do animal na data da aplicação.
            'piquete_id': animal['lote_id'],
            'piquete': animal['lot_name'],
          });
          return _json({'carencia_ate': carenciaAte}, status: 201);
        }
        if (request.method == 'GET' &&
            request.url.path == '/animais/BR0001/fotos') {
          return _json([]);
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/BR0001/pesagens') {
          weighingRequests++;
          expect(jsonDecode(request.body), {
            'peso': 401.2,
            'data': '2026-08-22',
            'method': 'medicao',
            'notes': '',
          });
          currentWeight = 401.2;
          return _json({
            'status': 'success',
            'message': 'Pesagem registrada com sucesso.',
            'animal_id': 'BR0001',
            'peso': currentWeight,
            'data': '2026-08-22',
          }, status: 201);
        }
        if (request.method == 'GET' && request.url.path == '/lotes') {
          return _json([
            {
              'id': 'P01',
              'nome': 'Piquete Central',
              'capacidade_ua': 30.0,
              'animais_ativos': currentLote == 'P01' ? 1 : 0,
            },
            {
              'id': 'P02',
              'nome': 'Piquete Norte',
              'capacidade_ua': 24.5,
              'animais_ativos': currentLote == 'P02' ? 1 : 0,
            },
          ]);
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/movimentar') {
          movementRequests++;
          expect(jsonDecode(request.body), {
            'animal_ids': ['BR0001'],
            'to_lote_id': 'P02',
            'movement_date': '2026-08-22',
            'reason': 'manejo',
            'notes': null,
            // A ficha foi carregada com o animal em P01: é o que o operador viu.
            'lote_origem_esperado': 'P01',
          });
          currentLote = 'P02';
          return _json({
            'movidos': ['BR0001'],
            'ja_no_destino': <String>[],
            'erros': <String>[],
          });
        }
        return _json({'detail': 'Não encontrado'}, status: 404);
      });

      SharedPreferences.setMockInitialValues({});
      final preferences = await SharedPreferences.getInstance();
      final api = ApiClient(
        tokenStore: MemoryTokenStore(),
        httpClient: client,
        baseUrl: 'http://mock.local',
      );

      await tester.pumpWidget(
        AgroTopApp(preferences: preferences, apiClient: api),
      );
      await tester.pumpAndSettle();
      expect(find.text('Gestão do rebanho'), findsOneWidget);

      await tester.enterText(find.byType(TextFormField).at(0), 'admin');
      await tester.enterText(find.byType(TextFormField).at(1), 'senha-segura');
      await tester.tap(find.text('Entrar'));
      await tester.pumpAndSettle();
      expect(find.text('BR0001'), findsOneWidget);
      expect(refreshRequests, 3);

      await tester.tap(find.byTooltip('Open navigation menu'));
      await tester.pumpAndSettle();
      expect(find.byKey(const ValueKey('alerts-badge')), findsOneWidget);
      expect(find.text('5'), findsOneWidget);
      final alertsButton = find.byKey(const ValueKey('open-alerts'));
      await tester.ensureVisible(alertsButton);
      await tester.tap(alertsButton);
      await tester.pumpAndSettle();
      expect(find.text('🔴 Animais Sumidos (1)'), findsOneWidget);
      expect(find.text('🟡 Em Período de Carência (1)'), findsOneWidget);
      expect(find.text('🟢 Prontos para Abate (1)'), findsOneWidget);
      expect(find.text('📦 Estoque Abaixo do Mínimo (1)'), findsOneWidget);
      expect(find.text('📉 Baixo Desempenho (1)'), findsOneWidget);
      expect(find.text('BR0099 — Nelore'), findsOneWidget);
      expect(find.text('Sal mineral'), findsOneWidget);

      final refresh = tester
          .state<RefreshIndicatorState>(
            find.byKey(const ValueKey('alerts-refresh')),
          )
          .show();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await refresh;
      await tester.pumpAndSettle();
      expect(find.text('✅ Nenhum animal sumido.'), findsOneWidget);
      expect(find.text('✅ Nenhum animal em carência.'), findsOneWidget);
      expect(
        find.text('✅ Todos os insumos com estoque adequado.'),
        findsOneWidget,
      );
      await tester.pageBack();
      await tester.pumpAndSettle();

      await tester.enterText(
        find.byKey(const ValueKey('animal-search')),
        'BR0001',
      );
      await tester.tap(find.widgetWithText(ListTile, 'BR0001'));
      await tester.pumpAndSettle();
      expect(find.text('382.4 kg'), findsOneWidget);
      expect(find.text('0.742 kg/dia'), findsOneWidget);

      // Verifica exibição inicial de carência e histórico vazio
      expect(find.text('Sem carência medicamentosa ativa'), findsOneWidget);
      expect(
        find.text('Animal liberado para comercialização/abate.'),
        findsOneWidget,
      );
      expect(find.byIcon(Icons.check_circle_outline), findsOneWidget);

      final historyCard = find.byKey(
        const ValueKey('medications-history-card'),
      );
      await tester.scrollUntilVisible(
        historyCard,
        300,
        scrollable: find.byType(Scrollable).last,
      );
      expect(find.text('Nenhuma aplicação registrada.'), findsOneWidget);

      // Fluxo de sanidade: abrir tela de medicamento
      final medicationButton = find.byKey(const ValueKey('open-medication'));
      await tester.drag(find.byType(Scrollable).last, const Offset(0, 1000));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        medicationButton,
        300,
        scrollable: find.byType(Scrollable).last,
      );
      await tester.tap(medicationButton);
      await tester.pumpAndSettle();
      expect(find.text('Sanidade BR0001'), findsOneWidget);
      expect(protocolosRequests, 1);

      // Selecionar protocolo
      await tester.tap(find.byKey(const ValueKey('protocol-dropdown')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Ivermectina 1% (7.6 ml)').last);
      await tester.pumpAndSettle();

      // Conferir campos preenchidos a partir do protocolo (dose_sugerida 7.6)
      expect(
        find.widgetWithText(TextFormField, 'Ivermectina 1%'),
        findsOneWidget,
      );
      expect(find.widgetWithText(TextFormField, '7.6'), findsOneWidget);
      expect(find.widgetWithText(TextFormField, 'Subcutânea'), findsOneWidget);
      expect(find.widgetWithText(TextFormField, '28'), findsOneWidget);

      // Editar dose para 8.0 (provando que tudo é editável)
      await tester.enterText(
        find.byKey(const ValueKey('medication-dose')),
        '8.0',
      );
      await tester.enterText(
        find.byKey(const ValueKey('medication-date')),
        '2026-08-22',
      );
      // A carência não tem valor presumido: é preciso informar.
      await tester.ensureVisible(find.byKey(const ValueKey('medication-withdrawal-days')));
      await tester.enterText(
        find.byKey(const ValueKey('medication-withdrawal-days')),
        '28',
      );
      // O formulário ganhou princípio ativo, lote e validade: o botão desce
      // além da dobra da janela de 390x844, então rola até ele antes de tocar.
      final salvarMedicamento = find.byKey(const ValueKey('save-medication'));
      await tester.ensureVisible(salvarMedicamento);
      await tester.pumpAndSettle();
      await tester.tap(salvarMedicamento);
      await tester.pumpAndSettle();

      expect(medicationRequests, 1);
      expect(find.text('Medicamento registrado com sucesso.'), findsOneWidget);

      // Conferir que a carência agora está ativa com ícone e texto
      expect(find.text('Em carência até 2026-09-19'), findsOneWidget);
      expect(
        find.text('Abate e comercialização restritos durante este período.'),
        findsOneWidget,
      );
      expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);

      await tester.scrollUntilVisible(
        historyCard,
        300,
        scrollable: find.byType(Scrollable).last,
      );
      expect(find.text('Histórico de aplicações (1)'), findsOneWidget);
      expect(find.textContaining('Ivermectina 1% · 8.0 ml'), findsOneWidget);
      // O histórico diz em que piquete o animal estava quando foi tratado.
      expect(
        find.textContaining('Piquete: Piquete Central'),
        findsOneWidget,
      );

      final weighingButton = find.byKey(const ValueKey('open-weighing'));
      await tester.drag(find.byType(Scrollable).last, const Offset(0, 1000));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        weighingButton,
        300,
        scrollable: find.byType(Scrollable).last,
      );
      await tester.tap(weighingButton);
      await tester.pumpAndSettle();
      expect(find.text('Pesagem BR0001'), findsOneWidget);

      await tester.enterText(
        find.byKey(const ValueKey('weighing-weight')),
        '401,2',
      );
      await tester.enterText(
        find.byKey(const ValueKey('weighing-date')),
        '2026-08-22',
      );
      await tester.tap(find.byKey(const ValueKey('weighing-method')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Estimado por medição (fita/fórmula)').last);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('save-weighing')));
      await tester.pumpAndSettle();

      expect(weighingRequests, 1);
      expect(find.text('Pesagem registrada com sucesso.'), findsOneWidget);
      expect(find.text('401.2 kg'), findsOneWidget);

      final movementButton = find.byKey(const ValueKey('open-movement'));
      await tester.drag(find.byType(Scrollable).last, const Offset(0, 1000));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        movementButton,
        300,
        scrollable: find.byType(Scrollable).last,
      );
      await tester.tap(movementButton);
      await tester.pumpAndSettle();
      expect(find.text('Piquete de destino'), findsOneWidget);

      await tester.tap(find.byKey(const ValueKey('movement-lote-P02')));
      await tester.enterText(
        find.byKey(const ValueKey('movement-date')),
        '2026-08-22',
      );
      await tester.tap(find.byKey(const ValueKey('confirm-movement')));
      await tester.pumpAndSettle();

      expect(movementRequests, 1);
      expect(find.text('Movidos (1)'), findsOneWidget);
      expect(find.text('Já estavam no destino (0)'), findsOneWidget);
      expect(find.text('Erros (0)'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('finish-movement')));
      await tester.pumpAndSettle();
      expect(find.text('Piquete: Piquete Norte'), findsOneWidget);

      Navigator.of(tester.element(find.byType(Scaffold))).pop();
      await tester.pumpAndSettle();
      expect(find.textContaining('P02'), findsOneWidget);
    },
  );

  testWidgets('servidor indisponível produz erro visível', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final preferences = await SharedPreferences.getInstance();
    final store = MemoryTokenStore()
      ..tokens = const StoredTokens(
        accessToken: 'access-live',
        refreshToken: 'refresh-valid',
      );
    final api = ApiClient(
      tokenStore: store,
      baseUrl: 'http://mock.local',
      httpClient: MockClient((_) => throw http.ClientException('sem conexão')),
    );

    await tester.pumpWidget(
      AgroTopApp(preferences: preferences, apiClient: api),
    );
    await tester.pumpAndSettle();

    expect(
      find.text(
        'Não foi possível conectar. Verifique sua internet e tente novamente.',
      ),
      findsOneWidget,
    );
    expect(find.byType(CircularProgressIndicator), findsNothing);
  });

  testWidgets('falha ao carregar alertas não bloqueia a lista de animais', (
    tester,
  ) async {
    final store = MemoryTokenStore()
      ..tokens = const StoredTokens(
        accessToken: 'access-live',
        refreshToken: 'refresh-valid',
      );
    final api = ApiClient(
      tokenStore: store,
      baseUrl: 'http://mock.local',
      httpClient: MockClient((request) async {
        if (request.method == 'GET' && request.url.path == '/animais') {
          return _json([
            {
              'id': 'BR0001',
              'breed': 'Nelore',
              'current_weight': 382.4,
              'status': 'ativo',
            },
          ]);
        }
        if (request.method == 'GET' && request.url.path == '/trato/pendentes') {
          return _json([]);
        }
        if (request.method == 'GET' && request.url.path == '/alertas') {
          return _json({'detail': 'indisponível'}, status: 503);
        }
        return _json({'detail': 'Não encontrado'}, status: 404);
      }),
    );

    await tester.pumpWidget(
      MaterialApp(
        home: AnimalsPage(
          api: api,
          themeMode: ThemeMode.light,
          onThemeChanged: (_) {},
          onUnauthorized: () {},
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('BR0001'), findsOneWidget);
    await tester.tap(find.byTooltip('Open navigation menu'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('open-alerts')), findsOneWidget);
    expect(find.byKey(const ValueKey('alerts-badge')), findsNothing);
  });

  testWidgets('foto é comprimida, enviada por multipart e aparece na galeria', (
    tester,
  ) async {
    final original = _testPhoto();
    Uint8List? uploaded;
    final api = ApiClient(
      tokenStore: MemoryTokenStore()
        ..tokens = const StoredTokens(
          accessToken: 'access-live',
          refreshToken: 'refresh-valid',
        ),
      baseUrl: 'http://mock.local',
      httpClient: MockClient((request) async {
        if (request.method == 'GET' &&
            request.url.path == '/animais/BR0001/fotos') {
          return _json(
            uploaded == null
                ? []
                : [
                    {'id': 1, 'taken_date': '2026-08-23', 'mime': 'image/jpeg'},
                  ],
          );
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/BR0001/fotos') {
          expect(
            request.headers['content-type'],
            startsWith('multipart/form-data; boundary='),
          );
          uploaded = _jpegFromMultipart(request.bodyBytes);
          return _json({'id': 1}, status: 201);
        }
        if (request.method == 'GET' && request.url.path == '/fotos/1') {
          return http.Response.bytes(
            uploaded!,
            200,
            headers: {'content-type': 'image/jpeg'},
          );
        }
        return _json({'detail': 'Não encontrado'}, status: 404);
      }),
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: AnimalPhotoSection(
              api: api,
              animalId: 'BR0001',
              onUnauthorized: () {},
              capturePhoto: () async => original,
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Nenhuma foto enviada'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('take-animal-photo')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('pending-animal-photo')), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('send-animal-photo')));
    await tester.pumpAndSettle();

    expect(uploaded, isNotNull);
    expect(uploaded!.length, lessThan(original.length));
    expect(find.text('Foto enviada com sucesso.'), findsOneWidget);
    expect(find.byKey(const ValueKey('animal-photo-1')), findsOneWidget);
    expect(find.byKey(const ValueKey('pending-animal-photo')), findsNothing);
  });

  testWidgets('erro de envio mantém a foto pronta para reenviar', (
    tester,
  ) async {
    final original = _testPhoto();
    var captureCalls = 0;
    var uploadCalls = 0;
    final api = ApiClient(
      tokenStore: MemoryTokenStore()
        ..tokens = const StoredTokens(
          accessToken: 'access-live',
          refreshToken: 'refresh-valid',
        ),
      baseUrl: 'http://mock.local',
      httpClient: MockClient((request) async {
        if (request.method == 'GET' &&
            request.url.path == '/animais/BR0001/fotos') {
          return _json([]);
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/BR0001/fotos') {
          uploadCalls++;
          if (uploadCalls == 1) {
            throw http.ClientException('sem conexão');
          }
          return _json({'id': 1}, status: 201);
        }
        return _json({'detail': 'Não encontrado'}, status: 404);
      }),
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: AnimalPhotoSection(
              api: api,
              animalId: 'BR0001',
              onUnauthorized: () {},
              capturePhoto: () async {
                captureCalls++;
                return original;
              },
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('take-animal-photo')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('send-animal-photo')));
    await tester.pumpAndSettle();

    expect(uploadCalls, 1);
    expect(captureCalls, 1);
    expect(
      find.text(
        'Falha de rede. A foto foi mantida para você tentar enviar novamente.',
      ),
      findsOneWidget,
    );
    expect(find.byKey(const ValueKey('pending-animal-photo')), findsOneWidget);
    expect(find.byKey(const ValueKey('send-animal-photo')), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('send-animal-photo')));
    await tester.pumpAndSettle();
    expect(uploadCalls, 2);
    expect(captureCalls, 1);
    expect(find.text('Foto enviada com sucesso.'), findsOneWidget);
  });

  testWidgets('seleção múltipla envia um POST e separa o resultado parcial', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    var movementRequests = 0;
    final sentIds = <String>[];
    Map<String, dynamic>? sentBody;
    final animals = ['BR0001', 'BR0002', 'BR0003']
        .map(
          (id) => {
            'id': id,
            'breed': 'Nelore',
            'sex': 'M',
            'current_weight': 360.0,
            'status': 'ativo',
            'lote_id': id == 'BR0002' ? 'P02' : 'P01',
            'lot_name': id == 'BR0002' ? 'Piquete Norte' : 'Piquete Central',
          },
        )
        .toList(growable: false);
    final api = ApiClient(
      tokenStore: MemoryTokenStore()
        ..tokens = const StoredTokens(
          accessToken: 'access-live',
          refreshToken: 'refresh-valid',
        ),
      baseUrl: 'http://mock.local',
      httpClient: MockClient((request) async {
        if (request.method == 'GET' && request.url.path == '/animais') {
          return _json(animals);
        }
        if (request.method == 'GET' && request.url.path == '/lotes') {
          return _json([
            {
              'id': 'P02',
              'nome': 'Piquete Norte',
              'capacidade_ua': 24.5,
              'animais_ativos': 1,
            },
          ]);
        }
        if (request.method == 'POST' &&
            request.url.path == '/animais/movimentar') {
          movementRequests++;
          final body = jsonDecode(request.body) as Map<String, dynamic>;
          sentBody = body;
          sentIds.addAll(List<String>.from(body['animal_ids'] as List));
          return _json({
            'movidos': ['BR0001'],
            'ja_no_destino': ['BR0002'],
            'erros': ['BR0003: animal bloqueado'],
          });
        }
        return _json({'detail': 'Não encontrado'}, status: 404);
      }),
    );

    await tester.pumpWidget(
      MaterialApp(
        theme: ThemeData(colorSchemeSeed: Colors.green),
        home: AnimalsPage(
          api: api,
          themeMode: ThemeMode.light,
          onThemeChanged: (_) {},
          onUnauthorized: () {},
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('start-animal-selection')));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ListTile, 'BR0001'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ListTile, 'BR0002'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ListTile, 'BR0003'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('move-selected-animals')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const ValueKey('movement-lote-P02')));
    await tester.enterText(
      find.byKey(const ValueKey('movement-date')),
      '2026-08-22',
    );
    await tester.tap(find.byKey(const ValueKey('confirm-movement')));
    await tester.pumpAndSettle();

    expect(movementRequests, 1);
    expect(sentIds, ['BR0001', 'BR0002', 'BR0003']);
    // Piquetes de origem diferentes (P01, P02, P01): cada animal leva o seu, no
    // mesmo pedido (tudo ou nada), e não há origem única.
    expect(sentBody!.containsKey('lote_origem_esperado'), isFalse);
    expect(sentBody!['origens_esperadas'], {
      'BR0001': 'P01',
      'BR0002': 'P02',
      'BR0003': 'P01',
    });
    expect(find.text('Movidos (1)'), findsOneWidget);
    expect(find.text('• BR0001'), findsOneWidget);
    expect(find.text('Já estavam no destino (1)'), findsOneWidget);
    expect(find.text('• BR0002'), findsOneWidget);
    expect(find.text('Erros (1)'), findsOneWidget);
    expect(find.text('• BR0003: animal bloqueado'), findsOneWidget);

    final alreadySection = find.byKey(
      const ValueKey('movement-result-already'),
    );
    final errorSection = find.byKey(const ValueKey('movement-result-errors'));
    final context = tester.element(errorSection);
    expect(
      tester
          .widget<Card>(
            find.descendant(of: alreadySection, matching: find.byType(Card)),
          )
          .color,
      Theme.of(context).colorScheme.tertiaryContainer,
    );
    expect(
      tester
          .widget<Card>(
            find.descendant(of: errorSection, matching: find.byType(Card)),
          )
          .color,
      Theme.of(context).colorScheme.errorContainer,
    );
    expect(
      find.descendant(
        of: alreadySection,
        matching: find.byIcon(Icons.info_outline),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: errorSection,
        matching: find.byIcon(Icons.error_outline),
      ),
      findsOneWidget,
    );
  });

  testWidgets('refresh recusado limpa tokens e volta ao login', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final preferences = await SharedPreferences.getInstance();
    final store = MemoryTokenStore()
      ..tokens = const StoredTokens(
        accessToken: 'access-expired',
        refreshToken: 'refresh-revoked',
      );
    final api = ApiClient(
      tokenStore: store,
      baseUrl: 'http://mock.local',
      httpClient: MockClient((request) async {
        if (request.url.path == '/auth/refresh') {
          expect(jsonDecode(request.body), {
            'refresh_token': 'refresh-revoked',
          });
          return _json({'detail': 'Refresh token revogado'}, status: 401);
        }
        return _json({'detail': 'Token expirado'}, status: 401);
      }),
    );

    await tester.pumpWidget(
      AgroTopApp(preferences: preferences, apiClient: api),
    );
    await tester.pumpAndSettle();

    expect(find.text('Gestão do rebanho'), findsOneWidget);
    expect(store.tokens, isNull);
  });

  testWidgets(
    'falha ao consultar sanidade nunca aparece como "liberado para abate"',
    (tester) async {
      final api = ApiClient(
        tokenStore: MemoryTokenStore(),
        httpClient: MockClient((request) async {
          if (request.url.path == '/animais/BR0001') {
            return _json({
              'id': 'BR0001',
              'breed': 'Nelore',
              'sex': 'M',
              'birth_date': '2024-03-10',
              'entry_weight': 278.2,
              'current_weight': 382.4,
              'target_weight': 500.0,
              'status': 'ativo',
              'lote_id': 'P01',
              'lot_name': 'Piquete Central',
              'animal_uuid': '123e4567-e89b-12d3-a456-426614174000',
            });
          }
          if (request.url.path == '/animais/BR0001/medicamentos') {
            return _json({'detail': 'Erro interno'}, status: 500);
          }
          return _json({'detail': 'Não encontrado'}, status: 404);
        }),
        baseUrl: 'http://mock.local',
      );
      await api.tokenStore.write(
        const StoredTokens(
          accessToken: 'access-live',
          refreshToken: 'refresh-valid',
        ),
      );

      await tester.pumpWidget(
        MaterialApp(
          home: AnimalDetailPage(
            api: api,
            id: 'BR0001',
            onUnauthorized: () {},
            onMovementCompleted: () {},
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Nunca afirme liberação quando a consulta de carência falhou.
      expect(find.text('Sem restrição de carência'), findsNothing);
      expect(
        find.text('Animal liberado para comercialização/abate.'),
        findsNothing,
      );
      expect(find.byKey(const ValueKey('carencia-status-card')), findsNothing);
      // Erro visível com opção de tentar de novo.
      expect(find.text('Tentar novamente'), findsOneWidget);
    },
  );

  testWidgets('ficha em carência mantém ações acessíveis em telas pequenas', (
    tester,
  ) async {
    final widths = [320.0, 360.0, 390.0, 430.0];
    final scales = [1.0, 1.3, 2.0];
    final layoutErrors = <String>[];
    void collectException(
      double width,
      double height,
      double scale,
      String phase,
    ) {
      final exception = tester.takeException();
      if (exception != null) {
        layoutErrors.add(
          '${width}x$height, escala $scale ($phase): $exception',
        );
      }
    }

    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    for (final width in widths) {
      final height = width == 320 ? 693.0 : 844.0;
      tester.view.physicalSize = Size(width, height);

      for (final scale in scales) {
        final api = _carenciaApi();
        await tester.pumpWidget(
          MaterialApp(
            home: AnimalDetailPage(
              api: api,
              id: 'BR0001',
              onUnauthorized: () {},
              onMovementCompleted: () {},
            ),
            builder: (context, child) => MediaQuery(
              data: MediaQuery.of(
                context,
              ).copyWith(textScaler: TextScaler.linear(scale)),
              child: child!,
            ),
          ),
        );
        await tester.pumpAndSettle();
        collectException(width, height, scale, 'carga');

        final carencia = find.byKey(const ValueKey('carencia-status-card'));
        final weighing = find.byKey(const ValueKey('open-weighing'));
        final medication = find.byKey(const ValueKey('open-medication'));
        final movement = find.byKey(const ValueKey('open-movement'));
        final actionRects = <Rect>[];
        expect(carencia, findsOneWidget);

        // ListView monta sob demanda; tornar cada ação visível prova que ela
        // continua acessível mesmo quando a escala empurra os botões para
        // baixo, em vez de confundir isso com ausência na árvore.
        for (final action in [weighing, medication, movement]) {
          await tester.scrollUntilVisible(
            action,
            300,
            scrollable: find.byType(Scrollable).last,
          );
          await tester.pumpAndSettle();
          collectException(width, height, scale, 'rolagem para ação');
          expect(action, findsOneWidget);
          actionRects.add(tester.getRect(action));
        }
        await tester.drag(find.byType(Scrollable).last, const Offset(0, 1000));
        await tester.pumpAndSettle();
        collectException(width, height, scale, 'retorno ao card');
        expect(carencia, findsOneWidget);
        await tester.ensureVisible(carencia);
        await tester.pumpAndSettle();
        collectException(width, height, scale, 'card visível');
        expect(actionRects, hasLength(3));
        expect(
          find.text('Abate e comercialização restritos durante este período.'),
          findsOneWidget,
        );

        final carenciaRect = tester.getRect(carencia);
        // Quando a altura do próprio card excede a altura disponível do viewport
        // (ex.: 320x693 em escala 2.0, onde o card tem 664px e o viewport tem 637px),
        // ele é inerentemente mais alto que uma única tela mas é totalmente alcançável
        // via scroll (comprovado pela rolagem para as ações abaixo dele).
        // Nesses casos, valida que o topo está visível na tela; quando o card cabe
        // por inteiro, valida que nem o topo nem o rodapé estão cortados.
        final cardFitsInViewport = carenciaRect.height <= (height - 56.0);
        if (carenciaRect.top < 0 ||
            (cardFitsInViewport && carenciaRect.bottom > height) ||
            (!cardFitsInViewport && carenciaRect.top > height)) {
          layoutErrors.add(
            '${width}x$height, escala $scale (card cortado): $carenciaRect',
          );
        }
      }
    }

    expect(
      layoutErrors,
      isEmpty,
      reason:
          'Layout da ficha do animal não deve apresentar overflows ou cortes indevidos: $layoutErrors',
    );
  });

  testWidgets(
    'Spec 0107: métricas da ficha adaptam à largura e escala sem overflow em larguras 320 a 600px',
    (tester) async {
      final widths = [320.0, 360.0, 390.0, 430.0, 600.0];
      final scales = [1.0, 1.3, 2.0];
      final layoutErrors = <String>[];
      void collectException(
        double width,
        double height,
        double scale,
        String phase,
      ) {
        final exception = tester.takeException();
        if (exception != null) {
          layoutErrors.add(
            '${width}x$height, escala $scale ($phase): $exception',
          );
        }
      }

      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      ApiClient createApi({required bool extremeValues}) {
        return ApiClient(
          tokenStore: MemoryTokenStore()
            ..tokens = const StoredTokens(
              accessToken: 'access-live',
              refreshToken: 'refresh-valid',
            ),
          baseUrl: 'http://mock.local',
          httpClient: MockClient((request) async {
            if (request.url.path == '/animais/BR0001/medicamentos') {
              return _json({
                'carencia_ate': null,
                'aplicacoes': <Map<String, dynamic>>[],
              });
            }
            if (request.url.path == '/animais/BR0001' ||
                request.url.path.startsWith('/animais/')) {
              return _json({
                'id': extremeValues
                    ? 'BR-9999999999-EXTREMAMENTE-LONGO'
                    : 'BR0001',
                'breed': 'Nelore',
                'sex': 'M',
                'birth_date': '2023-01-15',
                'status': 'Ativo',
                'lote_id': 'P01',
                'lot_name': 'Piquete 1',
                'animal_uuid': 'uuid-1234-5678',
                'entry_date': '2024-01-10',
                'current_weight': extremeValues ? 999.9 : 382.4,
                'entry_weight': extremeValues ? null : 280.0,
                'target_weight': extremeValues ? 999.9 : 520.0,
                'gmd_recent_kg_day': extremeValues ? 1.850 : 0.950,
                'gmd_total_kg_day': extremeValues ? null : 0.820,
                'fornecedor_name': extremeValues
                    ? 'Fazenda Fornecedora de Gado Extensivo do Pantanal Sul LTDA'
                    : 'Fazenda Modelo',
              });
            }
            return _json({'detail': 'Not found'}, status: 404);
          }),
        );
      }

      for (final width in widths) {
        final height = width == 320 ? 693.0 : (width == 600 ? 900.0 : 844.0);
        tester.view.physicalSize = Size(width, height);

        for (final scale in scales) {
          final isExtreme =
              (width == 320.0 && scale == 2.0) ||
              (width == 430.0 && scale == 1.0);
          final api = createApi(extremeValues: isExtreme);

          await tester.pumpWidget(
            MaterialApp(
              home: AnimalDetailPage(
                api: api,
                id: 'BR0001',
                onUnauthorized: () {},
                onMovementCompleted: () {},
              ),
              builder: (context, child) => MediaQuery(
                data: MediaQuery.of(
                  context,
                ).copyWith(textScaler: TextScaler.linear(scale)),
                child: child!,
              ),
            ),
          );
          await tester.pumpAndSettle();
          collectException(width, height, scale, 'carga');

          final metricLabels = [
            'Peso atual',
            'Peso de entrada',
            'GMD recente',
            'GMD total',
            'Peso-alvo',
          ];

          for (final label in metricLabels) {
            final labelFinder = find.text(label);
            await tester.scrollUntilVisible(
              labelFinder,
              150,
              scrollable: find.byType(Scrollable).last,
            );
            await tester.pumpAndSettle();
            collectException(width, height, scale, 'rolagem $label');

            expect(labelFinder, findsOneWidget);
            final cardFinder = find.ancestor(
              of: labelFinder,
              matching: find.byType(MetricCard),
            );
            expect(cardFinder, findsOneWidget);
            final rect = tester.getRect(cardFinder);
            expect(rect.width, greaterThan(0));
            expect(rect.height, greaterThan(0));
          }

          final metricWidgets =
              tester.widgetList<MetricCard>(find.byType(MetricCard)).toList();
          for (final card in metricWidgets) {
            if (card.label == 'Peso atual' ||
                card.label == 'GMD recente' ||
                card.label == 'Peso-alvo') {
              expect(
                card.isPrimary,
                isTrue,
                reason: '${card.label} deve ter destaque primário',
              );
            } else {
              expect(
                card.isPrimary,
                isFalse,
                reason: '${card.label} deve ser secundário',
              );
            }
          }

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pumpAndSettle();
        }
      }

      expect(
        layoutErrors,
        isEmpty,
        reason:
            'Métricas da ficha não devem produzir overflow em nenhuma largura ou escala: $layoutErrors',
      );
    },
  );
}

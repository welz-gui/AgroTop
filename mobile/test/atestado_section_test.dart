// O atestado da vacinação contra brucelose no app (#708 no servidor): listar, fotografar ou escolher
// um arquivo, enviar com a mesma chave nos reenvios, e abrir as imagens. Precisa de internet.
import 'dart:convert';
import 'dart:typed_data';

import 'package:agrotop_mobile/api_client.dart';
import 'package:agrotop_mobile/models.dart';
import 'package:agrotop_mobile/screens/atestado_section.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:image/image.dart' as image_lib;

class _Tokens implements TokenStore {
  const _Tokens();
  @override
  Future<void> clear() async {}
  @override
  Future<StoredTokens?> read() async =>
      const StoredTokens(accessToken: 'a', refreshToken: 'r');
  @override
  Future<void> write(StoredTokens tokens) async {}
}

const _hash = 'abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789';

class _FakeApi extends ApiClient {
  _FakeApi() : super(tokenStore: const _Tokens(), baseUrl: 'http://localhost:8000');

  List<Evidencia> itens = [];
  Object? erroNoEnvio;
  bool jaExiste = false;
  final enviados = <({String nome, int tamanho, String chave, Uint8List bytes})>[];
  final abertos = <int>[];
  Uint8List imagem = Uint8List(0);

  @override
  Future<List<Evidencia>> listAtestados(String vacinacaoId) async => itens;

  @override
  Future<bool> uploadAtestado(
    String vacinacaoId, {
    required Uint8List bytes,
    required String filename,
    required String idempotencyKey,
  }) async {
    enviados.add((nome: filename, tamanho: bytes.length, chave: idempotencyKey, bytes: bytes));
    if (erroNoEnvio != null) throw erroNoEnvio!;
    itens = [
      Evidencia(id: 7, mime: 'application/pdf', tamanhoBytes: bytes.length, sha256: _hash, nomeArquivo: filename),
    ];
    return jaExiste;
  }

  @override
  Future<Uint8List> getAtestado(String vacinacaoId, int evidenciaId) async {
    abertos.add(evidenciaId);
    return imagem;
  }
}

/// Uma foto grande (3000 x 2000) como a que a câmera entrega.
Uint8List _fotoGrande() => Uint8List.fromList(
  image_lib.encodeJpg(image_lib.Image(width: 3000, height: 2000), quality: 95),
);

void main() {
  late _FakeApi api;
  late bool deslogou;
  late Uint8List? foto;
  late ArquivoEscolhido? arquivo;

  setUp(() {
    api = _FakeApi();
    deslogou = false;
    foto = _fotoGrande();
    arquivo = (bytes: Uint8List.fromList(utf8.encode('%PDF-1.4 teste')), nome: 'atestado.pdf');
  });

  Future<void> abrir(WidgetTester tester) async {
    tester.view.physicalSize = const Size(800, 2000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: AtestadoSection(
              api: api,
              vacinacaoId: 'v1',
              onUnauthorized: () => deslogou = true,
              capturarFoto: () async => foto,
              escolherArquivo: () async => arquivo,
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
  }

  Future<void> tocar(WidgetTester tester, String chave) async {
    await tester.tap(find.byKey(ValueKey(chave)));
    await tester.pumpAndSettle();
  }

  testWidgets('lista os anexados com nome, tamanho e o começo do hash', (tester) async {
    api.itens = [
      const Evidencia(id: 3, mime: 'application/pdf', tamanhoBytes: 2048, sha256: _hash, nomeArquivo: 'sda.pdf'),
    ];
    await abrir(tester);

    expect(find.text('sda.pdf'), findsOneWidget);
    expect(find.textContaining('2 KB'), findsOneWidget);
    expect(find.textContaining('abcdef012345'), findsOneWidget);
    expect(find.textContaining('abra na web'), findsOneWidget);
    expect(find.textContaining('não marca a vacinação'), findsOneWidget);
  });

  testWidgets('escolher um PDF e enviar manda os bytes e recarrega a lista', (tester) async {
    await abrir(tester);
    expect(find.byKey(const ValueKey('atestado-enviar')), findsNothing, reason: 'nada escolhido ainda');

    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(api.enviados.single.nome, 'atestado.pdf');
    expect(api.enviados.single.bytes, arquivo!.bytes, reason: 'o arquivo vai como foi escolhido');
    expect(api.enviados.single.chave, isNotEmpty);
    expect(find.text('Atestado anexado.'), findsOneWidget);
    expect(find.text('atestado.pdf'), findsOneWidget);
    expect(find.byKey(const ValueKey('atestado-enviar')), findsNothing);
  });

  testWidgets('arquivo que já estava anexado avisa', (tester) async {
    api.jaExiste = true;
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(find.text('Esse arquivo já estava anexado.'), findsOneWidget);
  });

  testWidgets('foto da câmera vira JPEG reduzido a 2000 px, legível e menor que 5 MB', (tester) async {
    await abrir(tester);
    await tocar(tester, 'atestado-foto');
    await tocar(tester, 'atestado-enviar');

    final envio = api.enviados.single;
    expect(envio.nome, 'atestado.jpg');
    final imagem = image_lib.decodeImage(envio.bytes)!;
    expect(imagem.width, 2000, reason: 'o lado maior vai a 2000 px, e não a 1000 como na foto de animal');
    expect(envio.tamanho, lessThan(5 * 1024 * 1024));
  });

  testWidgets('arquivo acima de 5 MB nem é enviado', (tester) async {
    arquivo = (bytes: Uint8List(5 * 1024 * 1024 + 1), nome: 'grande.pdf');
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');

    expect(find.textContaining('limite de 5 MB'), findsOneWidget);
    expect(find.byKey(const ValueKey('atestado-enviar')), findsNothing);
    expect(api.enviados, isEmpty);
  });

  testWidgets('sem conexão o arquivo fica e o reenvio usa a mesma chave', (tester) async {
    api.erroNoEnvio = Exception('SocketException');
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(find.textContaining('precisa de internet'), findsOneWidget);
    expect(find.byKey(const ValueKey('atestado-enviar')), findsOneWidget, reason: 'o arquivo foi mantido');

    api.erroNoEnvio = null;
    await tocar(tester, 'atestado-enviar');

    expect(api.enviados.map((e) => e.chave).toSet().length, 1, reason: 'a mesma chave nas duas tentativas');
    expect(find.text('Atestado anexado.'), findsOneWidget);
  });

  testWidgets('um arquivo novo ganha uma chave nova', (tester) async {
    api.erroNoEnvio = Exception('SocketException');
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(api.enviados.map((e) => e.chave).toSet().length, 2);
  });

  testWidgets('recusa do servidor aparece e o arquivo fica', (tester) async {
    api.erroNoEnvio = const ApiException('Tipo de arquivo não aceito.', statusCode: 415);
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(find.textContaining('Tipo de arquivo não aceito.'), findsOneWidget);
    expect(find.byKey(const ValueKey('atestado-enviar')), findsOneWidget);
    expect(deslogou, isFalse);
  });

  testWidgets('401 pede login', (tester) async {
    api.erroNoEnvio = const ApiException('Sessão expirada.', statusCode: 401);
    await abrir(tester);
    await tocar(tester, 'atestado-arquivo');
    await tocar(tester, 'atestado-enviar');

    expect(deslogou, isTrue);
  });

  testWidgets('tocar numa imagem abre; num PDF não há o que abrir no app', (tester) async {
    api.imagem = Uint8List.fromList(image_lib.encodePng(image_lib.Image(width: 4, height: 4)));
    api.itens = [
      const Evidencia(id: 1, mime: 'image/png', tamanhoBytes: 99, sha256: _hash, nomeArquivo: 'foto.png'),
      const Evidencia(id: 2, mime: 'application/pdf', tamanhoBytes: 99, sha256: _hash, nomeArquivo: 'doc.pdf'),
    ];
    await abrir(tester);

    await tester.tap(find.text('doc.pdf'));
    await tester.pumpAndSettle();
    expect(api.abertos, isEmpty);

    await tester.tap(find.text('foto.png'));
    await tester.pumpAndSettle();
    expect(api.abertos, [1]);
    expect(find.byKey(const ValueKey('atestado-imagem')), findsOneWidget);
  });

  group('ApiClient', () {
    test('lista, envia (multipart com chave) e baixa os bytes', () async {
      final pedidos = <http.Request>[];
      final cliente = ApiClient(
        tokenStore: const _Tokens(),
        baseUrl: 'http://api.local',
        httpClient: MockClient((request) async {
          pedidos.add(request);
          if (request.method == 'POST') {
            return http.Response(
              '{"id":7,"sha256":"$_hash","mime":"application/pdf","tamanho_bytes":4,"ja_existia":true}',
              201,
              headers: {'content-type': 'application/json'},
            );
          }
          if (request.url.path.endsWith('/7')) {
            return http.Response.bytes([1, 2, 3, 255], 200, headers: {'content-type': 'application/pdf'});
          }
          return http.Response(
            '[{"id":7,"tipo":"atestado","mime":"application/pdf","nome_arquivo":"a.pdf",'
            '"tamanho_bytes":4,"sha256":"$_hash","enviado_por":"op","enviado_em":"2026-12-02"}]',
            200,
            headers: {'content-type': 'application/json'},
          );
        }),
      );

      final itens = await cliente.listAtestados('v 1');
      expect((itens.single.id, itens.single.nomeArquivo, itens.single.eImagem), (7, 'a.pdf', false));
      expect(pedidos.last.url.toString(), 'http://api.local/vacinacoes-brucelose/v%201/atestados');

      final jaExistia = await cliente.uploadAtestado(
        'v1',
        bytes: Uint8List.fromList([37, 80, 68, 70]),
        filename: 'a.pdf',
        idempotencyKey: 'chave-1',
      );
      expect(jaExistia, isTrue);
      final envio = pedidos.last;
      expect(envio.headers['Idempotency-Key'], 'chave-1');
      expect(envio.headers['content-type'], startsWith('multipart/form-data'));
      expect(utf8.decode(envio.bodyBytes, allowMalformed: true), contains('name="arquivo"; filename="a.pdf"'));

      expect(await cliente.getAtestado('v1', 7), [1, 2, 3, 255]);
    });

    test('recusa do servidor vira ApiException com a mensagem dele', () async {
      final cliente = ApiClient(
        tokenStore: const _Tokens(),
        baseUrl: 'http://api.local',
        httpClient: MockClient(
          (request) async => http.Response('{"detail":"O arquivo passa do limite de 5 MB."}', 413,
              headers: {'content-type': 'application/json'}),
        ),
      );

      await expectLater(
        cliente.uploadAtestado('v1', bytes: Uint8List(1), filename: 'a.pdf', idempotencyKey: 'k'),
        throwsA(isA<ApiException>()
            .having((e) => e.statusCode, 'status', 413)
            .having((e) => e.message, 'mensagem', contains('5 MB'))),
      );
    });
  });
}

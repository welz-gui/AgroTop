import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:http_parser/http_parser.dart';

import 'device_id.dart';
import 'models.dart';
import 'tempo_limite.dart';

class StoredTokens {
  const StoredTokens({required this.accessToken, required this.refreshToken});

  final String accessToken;
  final String refreshToken;
}

/// Quem está usando o app neste aparelho. `id` é o do servidor; `nome` é o login.
typedef UsuarioDoApp = ({String id, String nome});

abstract interface class TokenStore {
  Future<StoredTokens?> read();
  Future<void> write(StoredTokens tokens);
  Future<void> clear();
}

class ApiException implements Exception {
  const ApiException(
    this.message, {
    this.statusCode,
    this.emProcessamento = false,
  });

  final String message;
  final int? statusCode;

  /// 409 "a chave de idempotência ainda está em processamento": o servidor está
  /// concluindo este mesmo pedido (um reenvio chegou antes de ele terminar). Não é
  /// recusa: o item deve ficar pendente e ser reenviado, nunca descartado.
  final bool emProcessamento;

  /// O pedido pode dar certo mais tarde sem o usuário mudar nada: o servidor tropeçou (5xx, 408, 429),
  /// ainda conclui este mesmo pedido, ou a sessão venceu (401: resolve entrando de novo). A fila
  /// offline guarda o item e reenvia, e nunca o descarta por isso. Recusa de negócio (4xx) é definitiva.
  bool get reenviavel => emProcessamento || statusCode == 401 || servidorTropecou;

  /// O servidor tropeçou (5xx, 408, 429): o pedido pode dar certo daqui a pouco sem o usuário mudar
  /// nada. No registro direto, a tela guarda o registro na fila em vez de mostrar erro.
  bool get servidorTropecou {
    final s = statusCode;
    return s == 408 || s == 429 || (s != null && s >= 500);
  }

  @override
  String toString() => message;
}

class LoginResult {
  const LoginResult(this.user);

  final SessionUser user;
}

class ApiClient {
  ApiClient({
    required this.tokenStore,
    this.deviceIdStore,
    http.Client? httpClient,
    String? baseUrl,
    Duration? tempoLimite,
  }) : _http = ClienteComTempoLimite(
         httpClient ?? http.Client(),
         limite: tempoLimite ?? kTempoLimiteDeRede,
       ),
       baseUrl =
           baseUrl ??
           const String.fromEnvironment(
             'AGROTOP_API_URL',
             defaultValue: 'http://10.0.2.2:8000',
           );

  final TokenStore tokenStore;

  /// Onde fica o id deste aparelho. Sem ele (testes), nenhuma chamada leva `X-Device-Id`.
  final DeviceIdStore? deviceIdStore;
  final http.Client _http;
  final String baseUrl;
  Future<String?>? _idDoAparelho;
  StoredTokens? _tokens;
  UsuarioDoApp? _usuario;

  /// O último a entrar neste aparelho. Continua valendo com a sessão vencida: o registro feito
  /// nessa hora ainda é dele, e não de quem entrar depois.
  UsuarioDoApp? get usuario => _usuario;

  void _definirSessao(StoredTokens? tokens) {
    _tokens = tokens;
    final claims = _claims;
    if (claims?['sub'] case final String id) {
      _usuario = (id: id, nome: claims!['username']?.toString() ?? id);
    }
  }

  Map<dynamic, dynamic>? get _claims {
    try {
      final payload = _tokens!.accessToken.split('.')[1];
      return jsonDecode(utf8.decode(base64Url.decode(base64Url.normalize(payload)))) as Map;
    } catch (_) {
      return null;
    }
  }

  /// O papel vem no próprio token de acesso, renovado pelo servidor. Aqui só decide o que a tela
  /// oferece: quem barra é a API (403). Token ilegível conta como não operador, e a API responde.
  bool get ehOperador => _claims?['role'] == 'operator';

  Future<bool> restoreSession() async {
    _definirSessao(await tokenStore.read());
    return _tokens != null;
  }

  Future<LoginResult> login(String username, String password) async {
    final response = await _http.post(
      Uri.parse('$baseUrl/auth/login'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode({'username': username, 'password': password}),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível entrar.'),
        statusCode: response.statusCode,
      );
    }
    final tokens = StoredTokens(
      accessToken: body['access_token'] as String,
      refreshToken: body['refresh_token'] as String,
    );
    _definirSessao(tokens);
    await tokenStore.write(tokens);
    return LoginResult(
      SessionUser.fromJson(body['user'] as Map<String, dynamic>),
    );
  }

  Future<List<AnimalSummary>> listAnimals({
    int skip = 0,
    int limit = 50,
    String status = 'ativo',
    String? q,
  }) async {
    final queryParameters = {
      'skip': '$skip',
      'limit': '$limit',
      'status': status,
      if (q != null && q.isNotEmpty) 'q': q,
    };
    final uri = Uri.parse(
      '$baseUrl/animais',
    ).replace(queryParameters: queryParameters);
    final response = await _authorized(
      (headers) => _http.get(uri, headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os animais.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => AnimalSummary.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<AnimalDetail> getAnimal(String id) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/animais/${Uri.encodeComponent(id)}'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar a ficha.'),
        statusCode: response.statusCode,
      );
    }
    return AnimalDetail.fromJson(body as Map<String, dynamic>);
  }

  Future<WeighingResult> registerWeighing(
    String animalId, {
    required double peso,
    required String data,
    String method = 'pesado',
    String notes = '',
    String? idempotencyKey,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/animais/${Uri.encodeComponent(animalId)}/pesagens'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({
          'peso': peso,
          'data': data,
          'method': method,
          'notes': notes,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível registrar a pesagem.'),
        statusCode: response.statusCode,
      );
    }
    return WeighingResult.fromJson(body as Map<String, dynamic>);
  }

  Future<List<LoteSummary>> listLotes() async {
    final response = await _authorized(
      (headers) => _http.get(Uri.parse('$baseUrl/lotes'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os piquetes.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => LoteSummary.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<LoteSummary> createLote({
    required String id,
    required String name,
    required double areaHa,
    required double capacityUa,
    String notes = '',
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/lotes'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
        },
        body: jsonEncode({
          'id': id,
          'nome': name,
          'area_ha': areaHa,
          'capacidade_ua': capacityUa,
          'observacoes': notes,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível criar o lote.'),
        statusCode: response.statusCode,
      );
    }
    return LoteSummary.fromJson(body as Map<String, dynamic>);
  }

  Future<PerimetroResult> savePerimetro(
    String loteId, {
    required List<List<double>> pontos,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/lotes/${Uri.encodeComponent(loteId)}/perimetro'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
        },
        body: jsonEncode({'pontos': pontos}),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível salvar o perímetro.'),
        statusCode: response.statusCode,
      );
    }
    return PerimetroResult.fromJson(body as Map<String, dynamic>);
  }


  Future<List<PendingFeeding>> listPendingFeedings() async {
    final response = await _authorized(
      (headers) =>
          _http.get(Uri.parse('$baseUrl/trato/pendentes'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os tratos pendentes.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => PendingFeeding.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<OperationalAlerts> getOperationalAlerts() async {
    final response = await _authorized(
      (headers) => _http.get(Uri.parse('$baseUrl/alertas'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os alertas operacionais.'),
        statusCode: response.statusCode,
      );
    }
    return OperationalAlerts.fromJson(body as Map<String, dynamic>);
  }

  Future<DashboardResumo> getDashboardResumo() async {
    final response = await _authorized(
      (headers) =>
          _http.get(Uri.parse('$baseUrl/dashboard/resumo'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar o resumo do rebanho.'),
        statusCode: response.statusCode,
      );
    }
    return DashboardResumo.fromJson(body as Map<String, dynamic>);
  }

  Future<List<RecomendacaoItem>> getRecomendacoes() async {
    final response = await _authorized(
      (headers) =>
          _http.get(Uri.parse('$baseUrl/recomendacoes'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as recomendações.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => RecomendacaoItem.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<List<InsumoInventario>> getEstoqueInventario() async {
    final response = await _authorized(
      (headers) => _http.get(Uri.parse('$baseUrl/estoque'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar o inventário de estoque.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => InsumoInventario.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<List<PrevisaoEstoqueItem>> getEstoquePrevisao() async {
    final response = await _authorized(
      (headers) =>
          _http.get(Uri.parse('$baseUrl/estoque/previsao'), headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar a previsão de estoque.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map(
          (item) => PrevisaoEstoqueItem.fromJson(item as Map<String, dynamic>),
        )
        .toList(growable: false);
  }

  Future<List<RelatorioInventarioItem>> getRelatorioInventario() async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/relatorios/inventario'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar o relatório de inventário.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map(
          (item) =>
              RelatorioInventarioItem.fromJson(item as Map<String, dynamic>),
        )
        .toList(growable: false);
  }

  Future<List<RelatorioPesagemItem>> getRelatorioPesagens() async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/relatorios/pesagens'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar o relatório de pesagens.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map(
          (item) => RelatorioPesagemItem.fromJson(item as Map<String, dynamic>),
        )
        .toList(growable: false);
  }

  Future<DeviceLookup?> findDevice(String codigoVisual) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/dispositivos/${Uri.encodeComponent(codigoVisual)}'),
        headers: headers,
      ),
    );
    if (response.statusCode == 404) return null;
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível buscar o dispositivo.'),
        statusCode: response.statusCode,
      );
    }
    return DeviceLookup.fromJson(body as Map<String, dynamic>);
  }

  Future<DeviceStatusUpdate> updateDeviceStatus(
    String id, {
    required String novoStatus,
    String? motivo,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/dispositivos/${Uri.encodeComponent(id)}/status'),
        headers: {...headers, 'Content-Type': 'application/json'},
        body: jsonEncode({'novo_status': novoStatus, 'motivo': motivo}),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível mudar a situação do dispositivo.'),
        statusCode: response.statusCode,
      );
    }
    return DeviceStatusUpdate.fromJson(body as Map<String, dynamic>);
  }

  Future<void> confirmFeeding(
    int planId, {
    required String situation,
    required double quantityApplied,
    required bool deductStock,
    String? notes,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/trato/$planId/confirmar'),
        headers: {...headers, 'Content-Type': 'application/json'},
        body: jsonEncode({
          'situacao': situation,
          'quantidade_aplicada': quantityApplied,
          'baixar_estoque': deductStock,
          'notas': notes,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível confirmar o trato.'),
        statusCode: response.statusCode,
      );
    }
  }

  Future<MovementResult> moveAnimals({
    required List<String> animalIds,
    required String toLoteId,
    required String movementDate,
    String? reason = 'manejo',
    String? notes,
    String? idempotencyKey,
    String? loteOrigemEsperado,
    Map<String, String>? origensEsperadas,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/animais/movimentar'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({
          'animal_ids': animalIds,
          'to_lote_id': toLoteId,
          'movement_date': movementDate,
          'reason': reason,
          'notes': notes,
          'lote_origem_esperado': ?loteOrigemEsperado,
          'origens_esperadas': ?origensEsperadas,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível movimentar os animais.'),
        statusCode: response.statusCode,
      );
    }
    return MovementResult.fromJson(body as Map<String, dynamic>);
  }

  Future<List<ProtocoloSummary>> listProtocolos({String? animalId}) async {
    final uri = Uri.parse('$baseUrl/protocolos').replace(
      queryParameters: animalId == null ? null : {'animal_id': animalId},
    );
    final response = await _authorized(
      (headers) => _http.get(uri, headers: headers),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os protocolos.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => ProtocoloSummary.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<AnimalMedications> getAnimalMedications(String animalId) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}/medicamentos',
        ),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as informações de sanidade.'),
        statusCode: response.statusCode,
      );
    }
    return AnimalMedications.fromJson(body as Map<String, dynamic>);
  }

  Future<String?> registerMedication(
    String animalId, {
    required String medicamento,
    required double dose,
    required String unidade,
    required String via,
    required int carenciaDias,
    required String data,
    int? protocoloId,
    String? notas,
    String? idempotencyKey,
    String? principioAtivo,
    String? lote,
    String? validade,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}/medicamentos',
        ),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({
          'medicamento': medicamento,
          'dose': dose,
          'unidade': unidade,
          'via': via,
          'carencia_dias': carenciaDias,
          'data': data,
          'protocolo_id': protocoloId,
          'notas': notas,
          'principio_ativo': ?principioAtivo,
          'lote': ?lote,
          'validade': ?validade,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível registrar o medicamento.'),
        statusCode: response.statusCode,
      );
    }
    return body is Map<String, dynamic>
        ? body['carencia_ate'] as String?
        : null;
  }

  /// Corrige uma aplicação: o servidor cancela a original e grava a certa, ligada a ela.
  /// Devolve a carência vigente depois da correção.
  Future<String?> correctMedication(
    String animalId,
    int aplicacaoId, {
    required String medicamento,
    required double dose,
    required String unidade,
    required String via,
    required int carenciaDias,
    required String data,
    required String motivo,
    int? protocoloId,
    String? notas,
    String? idempotencyKey,
    String? principioAtivo,
    String? lote,
    String? validade,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}'
          '/medicamentos/$aplicacaoId/corrigir',
        ),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({
          'medicamento': medicamento,
          'dose': dose,
          'unidade': unidade,
          'via': via,
          'carencia_dias': carenciaDias,
          'data': data,
          'motivo': motivo,
          'protocolo_id': protocoloId,
          'notas': notas,
          'principio_ativo': ?principioAtivo,
          'lote': ?lote,
          'validade': ?validade,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível corrigir a aplicação.'),
        statusCode: response.statusCode,
      );
    }
    return body is Map<String, dynamic>
        ? body['carencia_ate'] as String?
        : null;
  }

  /// Cancela uma aplicação registrada por engano. O registro fica no histórico do
  /// servidor, com o motivo. Devolve a carência vigente depois do cancelamento.
  Future<String?> cancelMedication(
    String animalId,
    int aplicacaoId, {
    required String motivo,
    String? idempotencyKey,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}'
          '/medicamentos/$aplicacaoId/cancelar',
        ),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({'motivo': motivo}),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível cancelar a aplicação.'),
        statusCode: response.statusCode,
      );
    }
    return body is Map<String, dynamic>
        ? body['carencia_ate'] as String?
        : null;
  }

  /// Registra o ato de vacinação contra brucelose das fêmeas informadas. O ato nasce
  /// pendente no SDA: o AgroTop não registra nada lá.
  Future<BruceloseRegistered> registerBruceloseVaccination({
    required List<String> animalIds,
    required String data,
    required String produto,
    required String veterinarioNome,
    String? veterinarioCrmv,
    String? veterinarioUf,
    String? lote,
    String? validade,
    double dose = 2.0,
    String unidade = 'ml',
    String via = 'Subcutânea',
    String? notas,
    String? idempotencyKey,
  }) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl/vacinacoes-brucelose'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode({
          'animal_ids': animalIds,
          'data': data,
          'produto': produto,
          'veterinario_nome': veterinarioNome,
          'veterinario_crmv': ?veterinarioCrmv,
          'veterinario_uf': ?veterinarioUf,
          'lote': ?lote,
          'validade': ?validade,
          'dose': dose,
          'unidade': unidade,
          'via': via,
          'notas': ?notas,
        }),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível registrar a vacinação.'),
        statusCode: response.statusCode,
      );
    }
    return BruceloseRegistered.fromJson(body as Map<String, dynamic>);
  }

  Future<List<BruceloseVaccination>> listBruceloseVaccinations() async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/vacinacoes-brucelose'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as vacinações.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((e) => BruceloseVaccination.fromJson(e as Map<String, dynamic>))
        .toList(growable: false);
  }

  /// Os atestados anexados ao ato (sem os bytes), do mais recente ao mais antigo.
  Future<List<Evidencia>> listAtestados(String vacinacaoId) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse(
          '$baseUrl/vacinacoes-brucelose/${Uri.encodeComponent(vacinacaoId)}/atestados',
        ),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar os atestados.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((e) => Evidencia.fromJson(e as Map<String, dynamic>))
        .toList(growable: false);
  }

  /// Anexa o atestado (PDF, JPEG ou PNG, até 5 MB). Devolve `true` se o mesmo arquivo já estava
  /// anexado. A chave de idempotência é a mesma nos reenvios do mesmo arquivo.
  Future<bool> uploadAtestado(
    String vacinacaoId, {
    required Uint8List bytes,
    required String filename,
    required String idempotencyKey,
  }) async {
    final response = await _authorized((headers) async {
      final request =
          http.MultipartRequest(
              'POST',
              Uri.parse(
                '$baseUrl/vacinacoes-brucelose/${Uri.encodeComponent(vacinacaoId)}/atestados',
              ),
            )
            ..headers.addAll(headers)
            ..headers['Idempotency-Key'] = idempotencyKey
            ..files.add(
              http.MultipartFile.fromBytes('arquivo', bytes, filename: filename),
            );
      return http.Response.fromStream(await _http.send(request));
    });
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível anexar o atestado.'),
        statusCode: response.statusCode,
      );
    }
    return (body as Map<String, dynamic>)['ja_existia'] as bool;
  }

  /// Os bytes de um atestado.
  Future<Uint8List> getAtestado(String vacinacaoId, int evidenciaId) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse(
          '$baseUrl/vacinacoes-brucelose/${Uri.encodeComponent(vacinacaoId)}/atestados/$evidenciaId',
        ),
        headers: headers,
      ),
    );
    if (response.statusCode != 200) {
      dynamic body;
      try {
        body = _decode(response);
      } on ApiException {
        body = null;
      }
      throw ApiException(
        _message(body, 'Não foi possível abrir o atestado.'),
        statusCode: response.statusCode,
      );
    }
    return response.bodyBytes;
  }

  /// Um ato com a ficha dos animais.
  Future<BruceloseVaccination> getBruceloseVaccination(String id) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/vacinacoes-brucelose/${Uri.encodeComponent(id)}'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar a vacinação.'),
        statusCode: response.statusCode,
      );
    }
    return BruceloseVaccination.fromJson(body as Map<String, dynamic>);
  }

  /// Marca o ato como registrado no SDA. Só por confirmação de uma pessoa, com a
  /// referência do atestado emitido pelo SDA.
  Future<void> confirmBruceloseSda(
    String id, {
    required String referencia,
    String? idempotencyKey,
  }) async {
    await _revisar(
      '/vacinacoes-brucelose/${Uri.encodeComponent(id)}/confirmar-sda',
      {'referencia': referencia},
      idempotencyKey,
      'Não foi possível confirmar o registro no SDA.',
    );
  }

  /// Fecha a pendência sem registro no SDA, com justificativa.
  Future<void> bruceloseSdaException(
    String id, {
    required String justificativa,
    String? idempotencyKey,
  }) async {
    await _revisar(
      '/vacinacoes-brucelose/${Uri.encodeComponent(id)}/excecao-sda',
      {'justificativa': justificativa},
      idempotencyKey,
      'Não foi possível registrar a exceção.',
    );
  }

  /// Cancela o ato (e cada aplicação). Só antes do registro no SDA.
  Future<void> cancelBruceloseVaccination(
    String id, {
    required String motivo,
    String? idempotencyKey,
  }) async {
    await _revisar(
      '/vacinacoes-brucelose/${Uri.encodeComponent(id)}/cancelar',
      {'motivo': motivo},
      idempotencyKey,
      'Não foi possível cancelar a vacinação.',
    );
  }

  Future<List<WeighingRecord>> listAnimalWeighings(
    String animalId, {
    int limite = 10,
  }) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}/pesagens?limite=$limite',
        ),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as pesagens.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((e) => WeighingRecord.fromJson(e as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<List<MovementRecord>> listAnimalMovements(
    String animalId, {
    int limite = 10,
  }) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse(
          '$baseUrl/animais/${Uri.encodeComponent(animalId)}/movimentacoes?limite=$limite',
        ),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as movimentações.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((e) => MovementRecord.fromJson(e as Map<String, dynamic>))
        .toList(growable: false);
  }

  /// Faz um POST de revisão (corrigir ou cancelar) e devolve o corpo da resposta.
  Future<Map<String, dynamic>> _revisar(
    String caminho,
    Map<String, dynamic> corpo,
    String? idempotencyKey,
    String mensagemDeErro,
  ) async {
    final response = await _authorized(
      (headers) => _http.post(
        Uri.parse('$baseUrl$caminho'),
        headers: {
          ...headers,
          'Content-Type': 'application/json',
          if (idempotencyKey != null && idempotencyKey.isNotEmpty)
            'Idempotency-Key': idempotencyKey,
        },
        body: jsonEncode(corpo),
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, mensagemDeErro),
        statusCode: response.statusCode,
      );
    }
    return body is Map<String, dynamic> ? body : const {};
  }

  /// Corrige uma pesagem: o servidor cancela a original e grava a certa, ligada a ela.
  /// Devolve o peso atual do animal depois da correção.
  Future<double?> correctWeighing(
    String animalId,
    int pesagemId, {
    required double peso,
    required String data,
    required String method,
    required String motivo,
    String notes = '',
    String? idempotencyKey,
  }) async {
    final body = await _revisar(
      '/animais/${Uri.encodeComponent(animalId)}/pesagens/$pesagemId/corrigir',
      {
        'peso': peso,
        'data': data,
        'method': method,
        'notes': notes,
        'motivo': motivo,
      },
      idempotencyKey,
      'Não foi possível corrigir a pesagem.',
    );
    return (body['peso_atual'] as num?)?.toDouble();
  }

  /// Cancela uma pesagem lançada por engano. Devolve o peso atual do animal depois disso.
  Future<double?> cancelWeighing(
    String animalId,
    int pesagemId, {
    required String motivo,
    String? idempotencyKey,
  }) async {
    final body = await _revisar(
      '/animais/${Uri.encodeComponent(animalId)}/pesagens/$pesagemId/cancelar',
      {'motivo': motivo},
      idempotencyKey,
      'Não foi possível cancelar a pesagem.',
    );
    return (body['peso_atual'] as num?)?.toDouble();
  }

  /// Corrige a última movimentação: o animal volta à origem e vai ao destino certo.
  /// Devolve o piquete em que o animal ficou.
  Future<String?> correctMovement(
    String animalId,
    int movimentacaoId, {
    required String toLoteId,
    required String movementDate,
    required String motivo,
    String reason = 'manejo',
    String notes = '',
    String? idempotencyKey,
  }) async {
    final body = await _revisar(
      '/animais/${Uri.encodeComponent(animalId)}/movimentacoes/$movimentacaoId/corrigir',
      {
        'to_lote_id': toLoteId,
        'movement_date': movementDate,
        'reason': reason,
        'notes': notes,
        'motivo': motivo,
      },
      idempotencyKey,
      'Não foi possível corrigir a movimentação.',
    );
    return body['lote_atual'] as String?;
  }

  /// Cancela a última movimentação e devolve o animal ao piquete de origem. Devolve esse piquete.
  Future<String?> cancelMovement(
    String animalId,
    int movimentacaoId, {
    required String motivo,
    String? idempotencyKey,
  }) async {
    final body = await _revisar(
      '/animais/${Uri.encodeComponent(animalId)}/movimentacoes/$movimentacaoId/cancelar',
      {'motivo': motivo},
      idempotencyKey,
      'Não foi possível cancelar a movimentação.',
    );
    return body['lote_atual'] as String?;
  }

  Future<List<AnimalPhoto>> listAnimalPhotos(String animalId) async {
    final response = await _authorized(
      (headers) => _http.get(
        Uri.parse('$baseUrl/animais/${Uri.encodeComponent(animalId)}/fotos'),
        headers: headers,
      ),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível carregar as fotos.'),
        statusCode: response.statusCode,
      );
    }
    return (body as List<dynamic>)
        .map((item) => AnimalPhoto.fromJson(item as Map<String, dynamic>))
        .toList(growable: false);
  }

  Future<Uint8List> getAnimalPhoto(int photoId) async {
    final response = await _authorized(
      (headers) =>
          _http.get(Uri.parse('$baseUrl/fotos/$photoId'), headers: headers),
    );
    if (response.statusCode != 200) {
      dynamic body;
      try {
        body = _decode(response);
      } on ApiException {
        body = null;
      }
      throw ApiException(
        _message(body, 'Não foi possível carregar a foto.'),
        statusCode: response.statusCode,
      );
    }
    return response.bodyBytes;
  }

  Future<int> uploadAnimalPhoto(
    String animalId, {
    required Uint8List bytes,
    String? takenDate,
  }) async {
    final uri = Uri.parse(
      '$baseUrl/animais/${Uri.encodeComponent(animalId)}/fotos',
    );
    final response = await _authorized((headers) async {
      final request = http.MultipartRequest('POST', uri)
        ..headers.addAll(headers)
        ..files.add(
          http.MultipartFile.fromBytes(
            'arquivo',
            bytes,
            filename: 'animal.jpg',
            contentType: MediaType('image', 'jpeg'),
          ),
        );
      if (takenDate != null) request.fields['taken_date'] = takenDate;
      return http.Response.fromStream(await _http.send(request));
    });
    final body = _decode(response);
    if (response.statusCode != 201) {
      throw ApiException(
        _message(body, 'Não foi possível enviar a foto.'),
        statusCode: response.statusCode,
      );
    }
    return (body as Map<String, dynamic>)['id'] as int;
  }

  Future<CsvImportResult> importWeighingsCsv({
    required Uint8List bytes,
    required String filename,
    required bool confirmar,
  }) async {
    final response = await _authorized((headers) async {
      final request =
          http.MultipartRequest(
              'POST',
              Uri.parse('$baseUrl/pesagens/importar-csv'),
            )
            ..headers.addAll(headers)
            ..fields['confirmar'] = confirmar.toString()
            ..files.add(
              http.MultipartFile.fromBytes(
                'arquivo',
                bytes,
                filename: filename,
                contentType: MediaType('text', 'csv'),
              ),
            );
      return http.Response.fromStream(await _http.send(request));
    });
    final body = _decode(response);
    if (response.statusCode != 200) {
      throw ApiException(
        _message(body, 'Não foi possível importar as pesagens.'),
        statusCode: response.statusCode,
      );
    }
    return CsvImportResult.fromJson(body as Map<String, dynamic>);
  }

  Future<void> logout() async {
    final tokens = _tokens ?? await tokenStore.read();
    try {
      if (tokens != null) {
        await _http.post(
          Uri.parse('$baseUrl/auth/logout'),
          headers: const {'Content-Type': 'application/json'},
          body: jsonEncode({'refresh_token': tokens.refreshToken}),
        );
      }
    } finally {
      _tokens = null;
      await tokenStore.clear();
    }
  }

  Future<http.Response> _authorized(
    Future<http.Response> Function(Map<String, String> headers) send,
  ) async {
    final response = await _authorizedSemChecagem(send);
    _lancarSeEmProcessamento(response);
    return response;
  }

  /// Reconhece pelo código do corpo, e não por qualquer 409: há 409 de conflito de
  /// verdade (origem divergente na movimentação, id de lote repetido).
  void _lancarSeEmProcessamento(http.Response response) {
    if (response.statusCode != 409) return;
    try {
      final body = jsonDecode(utf8.decode(response.bodyBytes));
      final detail = body is Map<String, dynamic> ? body['detail'] : null;
      if (detail is Map && detail['codigo'] == 'em_processamento') {
        throw ApiException(
          (detail['mensagem'] as String?) ??
              'O servidor ainda está processando este pedido.',
          statusCode: 409,
          emProcessamento: true,
        );
      }
    } on FormatException {
      return;
    }
  }

  Future<http.Response> _authorizedSemChecagem(
    Future<http.Response> Function(Map<String, String> headers) send,
  ) async {
    var tokens = await _requireTokens();
    // O servidor grava o aparelho em cada evento e na trilha (PNIB §14.1); lido uma vez por execução.
    final store = deviceIdStore;
    final aparelho = await (_idDoAparelho ??= store == null
        ? Future<String?>.value(null)
        : obterIdDoAparelho(store));
    Map<String, String> cabecalhos(StoredTokens t) => {
      'Authorization': 'Bearer ${t.accessToken}',
      'X-Device-Id': ?aparelho,
    };
    var response = await send(cabecalhos(tokens));
    if (response.statusCode != 401) return response;

    tokens = await _refresh(tokens.refreshToken);
    response = await send(cabecalhos(tokens));
    if (response.statusCode == 401) await _encerrarSessao(tokens.refreshToken);
    return response;
  }

  Future<StoredTokens> _requireTokens() async {
    if (_tokens == null) _definirSessao(await tokenStore.read());
    if (_tokens == null) {
      throw const ApiException(
        'Sessão ausente. Entre novamente.',
        statusCode: 401,
      );
    }
    return _tokens!;
  }

  /// Só encerra a sessão que o servidor recusou: enquanto a resposta vinha, outra pessoa pode ter
  /// entrado no aparelho.
  Future<void> _encerrarSessao(String refreshToken) async {
    if (_tokens?.refreshToken != refreshToken) return;
    _tokens = null;
    await tokenStore.clear();
  }

  Future<StoredTokens> _refresh(String refreshToken) async {
    final response = await _http.post(
      Uri.parse('$baseUrl/auth/refresh'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode({'refresh_token': refreshToken}),
    );
    final body = _decode(response);
    if (response.statusCode != 200) {
      // Só um "não" do servidor ao token encerra a sessão. Servidor fora do ar (5xx, 429) não: o
      // token ainda vale, e a fila offline ainda precisa dele quando o servidor voltar.
      final tokenRecusado = const {400, 401, 403}.contains(response.statusCode);
      if (tokenRecusado) await _encerrarSessao(refreshToken);
      throw ApiException(
        _message(
          body,
          tokenRecusado
              ? 'Sessão expirada. Entre novamente.'
              : 'O servidor não respondeu agora. Tente de novo em instantes.',
        ),
        statusCode: response.statusCode,
      );
    }
    // Saiu, ou outra pessoa entrou, enquanto o servidor respondia: não reviver a sessão antiga.
    if (_tokens?.refreshToken != refreshToken) {
      throw const ApiException('Sessão encerrada. Entre novamente.', statusCode: 401);
    }
    final tokens = StoredTokens(
      accessToken: body['access_token'] as String,
      refreshToken: refreshToken,
    );
    _definirSessao(tokens);
    await tokenStore.write(tokens);
    return tokens;
  }

  dynamic _decode(http.Response response) {
    if (response.bodyBytes.isEmpty) return null;
    try {
      return jsonDecode(utf8.decode(response.bodyBytes));
    } on FormatException {
      throw ApiException(
        'A resposta do servidor veio num formato inesperado.',
        statusCode: response.statusCode,
      );
    }
  }

  String _message(dynamic body, String fallback) {
    if (body is! Map<String, dynamic>) return fallback;
    final detail = body['detail'];
    if (detail is String) return detail;
    // 409 de origem divergente na movimentação: {mensagem, divergentes, ...}.
    if (detail is Map && detail['mensagem'] is String) {
      return detail['mensagem'] as String;
    }
    if (detail is List && detail.isNotEmpty) {
      if (detail.first is String) {
        return detail.map((e) => e.toString()).join('\n');
      }
      if (detail.first is Map) {
        final message = (detail.first as Map)['msg'];
        if (message is String) return message;
      }
    }
    return fallback;
  }
}

import 'dart:convert';

import 'package:path/path.dart';
import 'package:sqflite/sqflite.dart';
import 'package:uuid/uuid.dart';

import 'api_client.dart';
import 'copy.dart';

class QueueItem {
  const QueueItem({
    this.id,
    required this.clientUuid,
    required this.endpoint,
    required this.metodo,
    required this.payloadJson,
    required this.criadoEm,
    this.tentativas = 0,
    this.ultimoErro,
    this.motivoRecusa,
    this.usuarioId,
    this.usuarioNome,
  });

  final int? id;
  final String clientUuid;
  final String endpoint;
  final String metodo;
  final String payloadJson;
  final DateTime criadoEm;
  final int tentativas;
  final String? ultimoErro;

  /// Preenchido = o servidor recusou: não é reenviado sozinho, espera a pessoa revisar.
  final String? motivoRecusa;

  /// De quem é o registro. Nulo só no que foi guardado antes de a fila separar por usuário.
  final String? usuarioId;
  final String? usuarioNome;

  Map<String, dynamic> toMap() => {
    if (id != null) 'id': id,
    'client_uuid': clientUuid,
    'endpoint': endpoint,
    'metodo': metodo,
    'payload_json': payloadJson,
    'criado_em': criadoEm.toIso8601String(),
    'tentativas': tentativas,
    'ultimo_erro': ultimoErro,
    // Só quando há recusa: assim um item novo grava também num banco sem a coluna.
    if (motivoRecusa != null) 'motivo_recusa': motivoRecusa,
    if (usuarioId != null) 'usuario_id': usuarioId,
    if (usuarioNome != null) 'usuario_nome': usuarioNome,
  };

  factory QueueItem.fromMap(Map<String, dynamic> map) => QueueItem(
    id: map['id'] as int?,
    clientUuid: map['client_uuid'] as String,
    endpoint: map['endpoint'] as String,
    metodo: map['metodo'] as String,
    payloadJson: map['payload_json'] as String,
    criadoEm: DateTime.parse(map['criado_em'] as String),
    tentativas: (map['tentativas'] as num?)?.toInt() ?? 0,
    ultimoErro: map['ultimo_erro'] as String?,
    motivoRecusa: map['motivo_recusa'] as String?,
    usuarioId: map['usuario_id'] as String?,
    usuarioNome: map['usuario_nome'] as String?,
  );

  QueueItem _com(Map<String, dynamic> campos) => QueueItem.fromMap({...toMap(), ...campos});

  Map<String, dynamic> get payload {
    try {
      return jsonDecode(payloadJson) as Map<String, dynamic>;
    } catch (_) {
      return const {};
    }
  }

  String get description {
    final p = payload;
    if (endpoint.contains('/pesagens')) {
      final peso = p['peso'] ?? '';
      final animalId = p['animal_id'] ?? endpoint.split('/')[2];
      return 'Pesagem $peso kg ($animalId)';
    }
    if (endpoint.contains('/medicamentos')) {
      final med = p['medicamento'] ?? 'Medicamento';
      final animalId = p['animal_id'] ?? endpoint.split('/')[2];
      return 'Medicamento $med ($animalId)';
    }
    if (endpoint.contains('/movimentar')) {
      final lote = p['to_lote_id'] ?? '';
      final animals = (p['animal_ids'] as List<dynamic>?)?.length ?? 1;
      return 'Movimentação de $animals animal(is) para $lote';
    }
    if (endpoint == '/vacinacoes-brucelose') {
      final n = (p['animal_ids'] as List<dynamic>?)?.length ?? 0;
      return 'Vacinação contra brucelose de $n animal(is)';
    }
    return '$metodo $endpoint';
  }
}

abstract class OfflineQueueStorage {
  Future<void> insert(QueueItem item);
  Future<List<QueueItem>> getAll();
  Future<void> delete(int id);
  Future<void> updateAttempt(int id, String error);
  Future<void> marcarRecusa(int id, String? motivo);
  Future<void> clear();
}

class SqfliteQueueStorage implements OfflineQueueStorage {
  SqfliteQueueStorage({Future<Database> Function()? databaseOpener})
      : _databaseOpener = databaseOpener ?? _defaultOpenDb;

  final Future<Database> Function() _databaseOpener;
  Database? _database;

  /// Versão 2: coluna `motivo_recusa`. Versão 3: de quem é o registro.
  static final opcoes = OpenDatabaseOptions(
    version: 3,
    onCreate: (db, version) => db.execute('''
      CREATE TABLE fila_pendente (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_uuid TEXT NOT NULL UNIQUE,
        endpoint TEXT NOT NULL,
        metodo TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        criado_em TEXT NOT NULL,
        tentativas INTEGER NOT NULL DEFAULT 0,
        ultimo_erro TEXT,
        motivo_recusa TEXT,
        usuario_id TEXT,
        usuario_nome TEXT
      )
    '''),
    onUpgrade: (db, antiga, nova) async {
      if (antiga < 2) await db.execute('ALTER TABLE fila_pendente ADD COLUMN motivo_recusa TEXT');
      if (antiga < 3) {
        await db.execute('ALTER TABLE fila_pendente ADD COLUMN usuario_id TEXT');
        await db.execute('ALTER TABLE fila_pendente ADD COLUMN usuario_nome TEXT');
      }
    },
  );

  static Future<Database> _defaultOpenDb() async {
    final dbPath = await getDatabasesPath();
    final path = join(dbPath, 'agrotop_offline.db');
    return databaseFactory.openDatabase(path, options: opcoes);
  }

  Future<Database> get _db async => _database ??= await _databaseOpener();

  @override
  Future<void> insert(QueueItem item) async {
    final db = await _db;
    await db.insert('fila_pendente', item.toMap());
  }

  @override
  Future<List<QueueItem>> getAll() async {
    final db = await _db;
    final rows = await db.query('fila_pendente', orderBy: 'id ASC');
    return rows.map(QueueItem.fromMap).toList(growable: false);
  }

  @override
  Future<void> delete(int id) async {
    final db = await _db;
    await db.delete('fila_pendente', where: 'id = ?', whereArgs: [id]);
  }

  @override
  Future<void> updateAttempt(int id, String error) async {
    final db = await _db;
    await db.rawUpdate(
      'UPDATE fila_pendente SET tentativas = tentativas + 1, ultimo_erro = ? WHERE id = ?',
      [error, id],
    );
  }

  @override
  Future<void> marcarRecusa(int id, String? motivo) async {
    final db = await _db;
    await db.update('fila_pendente', {'motivo_recusa': motivo}, where: 'id = ?', whereArgs: [id]);
  }

  @override
  Future<void> clear() async {
    final db = await _db;
    await db.delete('fila_pendente');
  }
}

class MemoryQueueStorage implements OfflineQueueStorage {
  int _nextId = 1;
  final List<QueueItem> _items = [];

  @override
  Future<void> insert(QueueItem item) async {
    final withId = item.id != null
        ? item
        : item._com({'id': _nextId++});
    _items.add(withId);
  }

  @override
  Future<List<QueueItem>> getAll() async => List.unmodifiable(_items);

  @override
  Future<void> delete(int id) async {
    _items.removeWhere((item) => item.id == id);
  }

  @override
  Future<void> updateAttempt(int id, String error) async {
    final index = _items.indexWhere((item) => item.id == id);
    if (index >= 0) {
      final old = _items[index];
      _items[index] = old._com({'tentativas': old.tentativas + 1, 'ultimo_erro': error});
    }
  }

  @override
  Future<void> marcarRecusa(int id, String? motivo) async {
    final index = _items.indexWhere((item) => item.id == id);
    if (index < 0) return;
    _items[index] = _items[index]._com({'motivo_recusa': motivo});
  }

  @override
  Future<void> clear() async {
    _items.clear();
  }
}

class SyncItemSuccess {
  const SyncItemSuccess({required this.item, required this.description});

  final QueueItem item;
  final String description;
}

class SyncItemPending {
  const SyncItemPending({
    required this.item,
    required this.description,
    this.reason,
  });

  final QueueItem item;
  final String description;
  final String? reason;
}

class SyncItemRejected {
  const SyncItemRejected({
    required this.item,
    required this.description,
    required this.reason,
  });

  final QueueItem item;
  final String description;
  final String reason;
}

class SyncReport {
  const SyncReport({
    required this.sincronizados,
    required this.pendentes,
    required this.rejeitados,
  });

  final List<SyncItemSuccess> sincronizados;
  final List<SyncItemPending> pendentes;
  final List<SyncItemRejected> rejeitados;

  bool get isClean => pendentes.isEmpty && rejeitados.isEmpty;
  int get total => sincronizados.length + pendentes.length + rejeitados.length;
}

/// O que a tela de sincronização diz de um item que ficou na fila por erro passageiro.
String _motivoPendente(ApiException e) {
  if (e.emProcessamento) {
    return 'O servidor ainda está processando este item; será reenviado na próxima sincronização.';
  }
  if (e.statusCode == 401) {
    return 'Sessão vencida. Entre de novo para enviar; o registro está guardado.';
  }
  return 'O servidor não conseguiu atender agora (erro ${e.statusCode}); será reenviado na próxima sincronização.';
}

class OfflineQueue {
  OfflineQueue({
    OfflineQueueStorage? storage,
    Future<Database> Function()? databaseOpener,
    UsuarioDoApp? Function()? usuario,
  }) : _storage = storage ??
            SqfliteQueueStorage(databaseOpener: databaseOpener),
       _usuario = usuario ?? (() => null);

  final OfflineQueueStorage _storage;

  /// Quem está usando o app agora: o registro é guardado no nome dele, e só o login dele o envia.
  /// Enviado com outro login, o servidor gravaria a autoria errada.
  final UsuarioDoApp? Function() _usuario;
  bool _isSyncing = false;

  /// Chaves que uma tela está enviando agora: a sincronização não as manda em paralelo. Vive só na
  /// memória, então um app reaberto reenvia tudo o que ficou gravado.
  final Set<String> _emEnvio = {};
  static const _uuid = Uuid();

  Future<String> enqueueWeighing({
    required String animalId,
    required double peso,
    required String data,
    String method = 'pesado',
    String notes = '',
    String? clientUuid,
  }) async {
    clientUuid ??= _uuid.v4();
    final payload = {
      'animal_id': animalId,
      'peso': peso,
      'data': data,
      'method': method,
      'notes': notes,
    };
    final item = QueueItem(
      clientUuid: clientUuid,
      endpoint: '/animais/$animalId/pesagens',
      metodo: 'POST',
      payloadJson: jsonEncode(payload),
      criadoEm: DateTime.now(),
    );
    await _inserir(item);
    return clientUuid;
  }

  Future<String> enqueueMedication({
    required String animalId,
    required String medicamento,
    required double dose,
    required String unidade,
    required String via,
    required int carenciaDias,
    required String data,
    int? protocoloId,
    String? notas,
    String? principioAtivo,
    String? lote,
    String? validade,
    String? clientUuid,
  }) async {
    clientUuid ??= _uuid.v4();
    final payload = {
      'animal_id': animalId,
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
    };
    final item = QueueItem(
      clientUuid: clientUuid,
      endpoint: '/animais/$animalId/medicamentos',
      metodo: 'POST',
      payloadJson: jsonEncode(payload),
      criadoEm: DateTime.now(),
    );
    await _inserir(item);
    return clientUuid;
  }

  Future<String> enqueueMovement({
    required List<String> animalIds,
    required String toLoteId,
    required String movementDate,
    String? reason = 'manejo',
    String? notes,
    String? loteOrigemEsperado,
    Map<String, String>? origensEsperadas,
    String? clientUuid,
  }) async {
    clientUuid ??= _uuid.v4();
    final payload = {
      'animal_ids': animalIds,
      'to_lote_id': toLoteId,
      'movement_date': movementDate,
      'reason': reason,
      'notes': notes,
      'lote_origem_esperado': ?loteOrigemEsperado,
      'origens_esperadas': ?origensEsperadas,
    };
    final item = QueueItem(
      clientUuid: clientUuid,
      endpoint: '/animais/movimentar',
      metodo: 'POST',
      payloadJson: jsonEncode(payload),
      criadoEm: DateTime.now(),
    );
    await _inserir(item);
    return clientUuid;
  }

  /// Enfileira o ato de vacinação contra brucelose. `clientUuid` é a chave de idempotência: quem
  /// já tentou enviar pela rede passa a mesma chave, então o reenvio não duplica o ato.
  Future<String> enqueueBruceloseVaccination({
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
    String? clientUuid,
  }) async {
    final chave = clientUuid ?? _uuid.v4();
    final payload = {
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
    };
    final item = QueueItem(
      clientUuid: chave,
      endpoint: '/vacinacoes-brucelose',
      metodo: 'POST',
      payloadJson: jsonEncode(payload),
      criadoEm: DateTime.now(),
    );
    await _inserir(item);
    return chave;
  }

  Future<void> _inserir(QueueItem item) {
    final dono = _usuario();
    return _storage.insert(item._com({'usuario_id': dono?.id, 'usuario_nome': dono?.nome}));
  }

  /// Item sem dono veio da versão anterior do app, que não guardava isso: vai com quem entrar.
  bool _meu(QueueItem i) => i.usuarioId == null || i.usuarioId == _usuario()?.id;

  /// Registros de outras pessoas guardados neste aparelho: login -> quantos.
  Future<Map<String, int>> deOutros() async {
    final total = <String, int>{};
    for (final i in await _storage.getAll()) {
      if (!_meu(i)) total.update(i.usuarioNome ?? i.usuarioId!, (n) => n + 1, ifAbsent: () => 1);
    }
    return total;
  }

  Future<int> countPending() async => (await getPendingItems()).length;

  /// O que ainda vai ser enviado. Os recusados ficam de fora: ver [getRecusados].
  Future<List<QueueItem>> getPendingItems() async =>
      (await _storage.getAll()).where((i) => _meu(i) && i.motivoRecusa == null).toList(growable: false);

  Future<List<QueueItem>> getRecusados() async =>
      (await _storage.getAll()).where((i) => _meu(i) && i.motivoRecusa != null).toList(growable: false);

  /// Devolve um recusado à fila, com a mesma chave: o que foi recusado não chegou a ser gravado.
  Future<void> reabrir(int id) => _storage.marcarRecusa(id, null);

  Future<void> deleteItem(int id) => _storage.delete(id);

  Future<void> recordAttempt(int id, String error) =>
      _storage.updateAttempt(id, error);

  Future<void> clear() => _storage.clear();

  /// Grava o registro ANTES de enviar e só o tira da fila com a resposta do servidor: se o app for
  /// fechado no meio do envio, ele sai na próxima sincronização, com a mesma chave (o servidor não
  /// grava em dobro).
  ///
  /// Devolve true com o envio confirmado e false quando o registro ficou na fila (sem rede ou
  /// servidor tropeçando). Recusa de negócio tira da fila e sobe o erro. Com a sessão vencida (401)
  /// o erro sobe, para a tela pedir login, e o registro fica guardado.
  Future<bool> enviarGuardando(
    String chave, {
    required Future<Object?> Function() guardar,
    required Future<void> Function() enviar,
    bool Function()? naTela,
  }) async {
    _emEnvio.add(chave);
    try {
      var guardado = true;
      try {
        await guardar();
      } catch (_) {
        guardado = false; // o banco local falhou: ainda dá para enviar, só sem rede de segurança
      }
      try {
        await enviar();
      } on ApiException catch (e) {
        if (!e.reenviavel) {
          // Com a tela aberta a pessoa lê o erro e corrige ali; fechada, fica para revisar.
          final viu = naTela?.call() ?? true;
          await _resolver(chave, recusa: viu ? null : e.message);
          rethrow;
        }
        if (!guardado) rethrow;
        if (e.statusCode == 401) {
          throw const ApiException(kSessaoVencidaGuardado, statusCode: 401);
        }
        return false;
      } catch (_) {
        if (!guardado) rethrow;
        return false;
      }
      await _resolver(chave);
      return true;
    } finally {
      _emEnvio.remove(chave);
    }
  }

  /// Sem `recusa`, apaga o item; com ela, guarda o motivo para a pessoa revisar.
  Future<void> _resolver(String chave, {String? recusa}) async {
    try {
      for (final item in await _storage.getAll()) {
        if (item.clientUuid != chave) continue;
        if (recusa == null) {
          await _storage.delete(item.id!);
        } else {
          await _storage.marcarRecusa(item.id!, recusa);
        }
      }
    } catch (_) {
      // Ficou na fila: o reenvio com a mesma chave recebe a resposta que o servidor já guardou.
    }
  }

  Future<SyncReport> sync(ApiClient api) async {
    if (_isSyncing) {
      return const SyncReport(
        sincronizados: [],
        pendentes: [],
        rejeitados: [],
      );
    }
    _isSyncing = true;
    final dono = _usuario()?.id;
    try {
      final items = (await getPendingItems())
          .where((item) => !_emEnvio.contains(item.clientUuid))
          .toList(growable: false);
      final sincronizados = <SyncItemSuccess>[];
      final pendentes = <SyncItemPending>[];
      final rejeitados = <SyncItemRejected>[];

      bool networkFailed = false;
      var motivoDosDemais = 'Falha de rede na fila.';

      for (var i = 0; i < items.length; i++) {
        final item = items[i];
        // Outra pessoa entrou no meio da sincronização: o resto espera o login do dono.
        if (_usuario()?.id != dono) break;
        if (networkFailed) {
          pendentes.add(
            SyncItemPending(
              item: item,
              description: item.description,
              reason: motivoDosDemais,
            ),
          );
          continue;
        }

        try {
          final p = item.payload;
          var naoEncontrados = const <String>[];
          if (item.endpoint.contains('/pesagens')) {
            final animalId =
                p['animal_id']?.toString() ?? item.endpoint.split('/')[2];
            await api.registerWeighing(
              animalId,
              peso: (p['peso'] as num).toDouble(),
              data: p['data'] as String,
              method: (p['method'] as String?) ?? 'pesado',
              notes: (p['notes'] as String?) ?? '',
              idempotencyKey: item.clientUuid,
            );
          } else if (item.endpoint.contains('/medicamentos')) {
            final animalId =
                p['animal_id']?.toString() ?? item.endpoint.split('/')[2];
            await api.registerMedication(
              animalId,
              medicamento: p['medicamento'] as String,
              dose: (p['dose'] as num).toDouble(),
              unidade: p['unidade'] as String,
              via: p['via'] as String,
              carenciaDias: (p['carencia_dias'] as num).toInt(),
              data: p['data'] as String,
              protocoloId: (p['protocolo_id'] as num?)?.toInt(),
              notas: p['notas'] as String?,
              idempotencyKey: item.clientUuid,
              // Itens enfileirados antes destes campos não os têm: null = não informado.
              principioAtivo: p['principio_ativo'] as String?,
              lote: p['lote'] as String?,
              validade: p['validade'] as String?,
            );
          } else if (item.endpoint.contains('/movimentar')) {
            final animalIds = (p['animal_ids'] as List<dynamic>)
                .map((e) => e.toString())
                .toList(growable: false);
            final movimento = await api.moveAnimals(
              animalIds: animalIds,
              toLoteId: p['to_lote_id'].toString(),
              movementDate: p['movement_date'] as String,
              reason: p['reason'] as String?,
              notes: p['notes'] as String?,
              idempotencyKey: item.clientUuid,
              // Itens enfileirados antes deste campo não o têm: null = não confere.
              loteOrigemEsperado: p['lote_origem_esperado']?.toString(),
              origensEsperadas: (p['origens_esperadas'] as Map<String, dynamic>?)
                  ?.map((k, v) => MapEntry(k, v.toString())),
            );
            naoEncontrados = movimento.erros;
          } else if (item.endpoint == '/vacinacoes-brucelose') {
            await api.registerBruceloseVaccination(
              animalIds: (p['animal_ids'] as List<dynamic>)
                  .map((e) => e.toString())
                  .toList(growable: false),
              data: p['data'] as String,
              produto: p['produto'] as String,
              veterinarioNome: p['veterinario_nome'] as String,
              veterinarioCrmv: p['veterinario_crmv'] as String?,
              veterinarioUf: p['veterinario_uf'] as String?,
              lote: p['lote'] as String?,
              validade: p['validade'] as String?,
              dose: (p['dose'] as num).toDouble(),
              unidade: p['unidade'] as String,
              via: p['via'] as String,
              notas: p['notas'] as String?,
              idempotencyKey: item.clientUuid,
            );
          }

          if (naoEncontrados.isNotEmpty) {
            final motivo = 'Não encontrado(s), não movido(s): ${naoEncontrados.join(', ')}';
            if (item.id != null) await _storage.marcarRecusa(item.id!, motivo);
            rejeitados.add(
              SyncItemRejected(item: item, description: item.description, reason: motivo),
            );
            continue;
          }
          if (item.id != null) await deleteItem(item.id!);
          sincronizados.add(
            SyncItemSuccess(item: item, description: item.description),
          );
        } on ApiException catch (e) {
          if (e.reenviavel) {
            // Não é recusa: o servidor ainda conclui este mesmo item, tropeçou (5xx, 429, 408) ou a
            // sessão venceu. O registro fica guardado e é reenviado com a mesma chave.
            if (item.id != null) await recordAttempt(item.id!, e.message);
            pendentes.add(
              SyncItemPending(
                item: item,
                description: item.description,
                reason: _motivoPendente(e),
              ),
            );
            // Servidor com problema (não sessão, não "ainda processando"): os demais falhariam do
            // mesmo jeito, e insistir só agrava um 429. Os demais esperam a próxima sincronização.
            if (!e.emProcessamento && e.statusCode != 401) {
              networkFailed = true;
              motivoDosDemais =
                  'O servidor não respondeu a um item anterior; este será reenviado depois.';
            }
            continue;
          }
          if (item.id != null) await _storage.marcarRecusa(item.id!, e.message);
          rejeitados.add(
            SyncItemRejected(
              item: item,
              description: item.description,
              reason: e.message,
            ),
          );
        } catch (e) {
          networkFailed = true;
          if (item.id != null) {
            await recordAttempt(item.id!, e.toString());
          }
          pendentes.add(
            SyncItemPending(
              item: item,
              description: item.description,
              reason: 'Sem conexão.',
            ),
          );
        }
      }

      return SyncReport(
        sincronizados: sincronizados,
        pendentes: pendentes,
        rejeitados: rejeitados,
      );
    } finally {
      _isSyncing = false;
    }
  }
}

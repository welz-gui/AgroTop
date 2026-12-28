import 'package:flutter/material.dart';
import 'package:uuid/uuid.dart';

import '../api_client.dart';
import '../copy.dart';
import '../models.dart';
import '../offline_queue.dart';
import '../shallow_cache.dart';
import 'offline_cache_banner.dart';

/// Piquete de origem comum a todos os animais, ou null se não há um só.
///
/// Seleção com piquetes diferentes (ou algum sem piquete) não tem origem comum:
/// o pedido leva então o mapa de [origensPorAnimal].
String? origemComum(Iterable<Object?> lotes) {
  String? comum;
  for (final lote in lotes) {
    final atual = lote?.toString();
    if (atual == null || atual.isEmpty) return null;
    if (comum != null && comum != atual) return null;
    comum = atual;
  }
  return comum;
}

/// Animal → piquete em que o operador o viu, só para os de piquete conhecido.
///
/// Vai no mesmo pedido quando a seleção mistura piquetes: o servidor confere cada
/// animal com a sua origem e recusa o lote inteiro se algum divergir (tudo ou nada,
/// um único item na fila). Animal sem piquete conhecido fica de fora: não se confere.
/// Vazio vira null, para o campo nem ir no pedido.
Map<String, String>? origensPorAnimal(
  Iterable<String> animalIds,
  Map<String, Object?> loteVisto,
) {
  final mapa = <String, String>{};
  for (final id in animalIds) {
    final lote = loteVisto[id]?.toString();
    if (lote != null && lote.isNotEmpty) mapa[id] = lote;
  }
  return mapa.isEmpty ? null : mapa;
}

class MovementPage extends StatefulWidget {
  const MovementPage({
    super.key,
    required this.api,
    required this.animalIds,
    required this.onUnauthorized,
    this.initialDate,
    this.offlineQueue,
    this.shallowCache,
    this.loteOrigemEsperado,
    this.origensEsperadas,
  });

  final ApiClient api;
  final List<String> animalIds;
  // Piquete em que o operador viu os animais. O servidor recusa a movimentação
  // (409) se algum já estiver em outro, em vez de gravar com a origem errada.
  final String? loteOrigemEsperado;
  // Seleção com piquetes diferentes: animal → piquete em que foi visto.
  final Map<String, String>? origensEsperadas;
  final VoidCallback onUnauthorized;
  final DateTime? initialDate;
  final OfflineQueue? offlineQueue;
  final ShallowCache? shallowCache;

  @override
  State<MovementPage> createState() => _MovementPageState();
}

class _MovementPageState extends State<MovementPage> {
  late final Future<List<LoteSummary>> _lotes;
  late final TextEditingController _date;
  late final OfflineQueue _offlineQueue;
  late final ShallowCache? _shallowCache;
  final _notes = TextEditingController();
  String? _selectedLoteId;
  bool _saving = false;
  String? _error;
  MovementResult? _result;
  String? _lotesFromCacheTime;

  @override
  void initState() {
    super.initState();
    _offlineQueue = widget.offlineQueue ?? OfflineQueue();
    _shallowCache = widget.shallowCache;
    _lotes = _loadLotes();
    _date = TextEditingController(
      text: _formatDate(widget.initialDate ?? DateTime.now()),
    );
  }

  Future<List<LoteSummary>> _loadLotes() async {
    try {
      final lotes = await widget.api.listLotes();
      await _shallowCache?.saveLotes(lotes);
      _lotesFromCacheTime = null;
      return lotes;
    } on ApiException {
      rethrow;
    } catch (_) {
      final cached = _shallowCache?.getLotes();
      if (cached != null) {
        _lotesFromCacheTime = cached.formattedTime;
        return cached.data;
      }
      rethrow;
    }
  }

  @override
  void dispose() {
    _date.dispose();
    _notes.dispose();
    super.dispose();
  }

  String _formatDate(DateTime value) =>
      '${value.year.toString().padLeft(4, '0')}-'
      '${value.month.toString().padLeft(2, '0')}-'
      '${value.day.toString().padLeft(2, '0')}';

  Future<void> _pickDate() async {
    final current = DateTime.tryParse(_date.text) ?? DateTime.now();
    final selected = await showDatePicker(
      context: context,
      initialDate: current,
      firstDate: DateTime(2000),
      lastDate: DateTime.now(),
    );
    if (selected != null) setState(() => _date.text = _formatDate(selected));
  }

  bool _validDate() {
    final parsed = DateTime.tryParse(_date.text);
    return parsed != null && _formatDate(parsed) == _date.text;
  }

  Future<void> _submit() async {
    if (_selectedLoteId == null) {
      setState(() => _error = 'Escolha o piquete de destino.');
      return;
    }
    if (!_validDate()) {
      setState(() => _error = 'Informe uma data válida no formato AAAA-MM-DD.');
      return;
    }
    setState(() {
      _saving = true;
      _error = null;
    });
    final toLote = _selectedLoteId!;
    final dateVal = _date.text;
    final notesVal = _notes.text.trim().isEmpty ? null : _notes.text.trim();
    // A mesma chave vai na tentativa pela rede e, se ela falhar, na fila: se a tentativa tinha
    // chegado e só a resposta se perdeu, o reenvio não repete a movimentação.
    final chave = const Uuid().v4();
    late MovementResult result;
    void mostrarGuardado() {
      if (!mounted) return;
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(kOfflineEnfileirado)));
      Navigator.of(context).pop(true);
    }

    try {
      final enviado = await _offlineQueue.enviarGuardando(
        chave,
        naTela: () => mounted,
        guardar: () => _offlineQueue.enqueueMovement(
          animalIds: widget.animalIds,
          toLoteId: toLote,
          movementDate: dateVal,
          notes: notesVal,
          loteOrigemEsperado: widget.loteOrigemEsperado,
          origensEsperadas: widget.origensEsperadas,
          clientUuid: chave,
        ),
        enviar: () async => result = await widget.api.moveAnimals(
          animalIds: widget.animalIds,
          toLoteId: toLote,
          movementDate: dateVal,
          notes: notesVal,
          idempotencyKey: chave,
          loteOrigemEsperado: widget.loteOrigemEsperado,
          origensEsperadas: widget.origensEsperadas,
        ),
      );
      if (!enviado) return mostrarGuardado();
      if (mounted) setState(() => _result = result);
    } on ApiException catch (error) {
      if (!mounted) return;
      if (error.statusCode == 401) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(error.message)));
        Navigator.of(context).popUntil((route) => route.isFirst);
        widget.onUnauthorized();
      } else {
        setState(() => _error = error.message);
      }
    } catch (_) {
      // Sem rede E sem banco local: o que foi digitado continua na tela.
      if (mounted) setState(() => _error = kNaoGuardado);
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final result = _result;
    return Scaffold(
      appBar: AppBar(
        title: Text(
          result == null ? 'Mover de piquete' : 'Resultado da movimentação',
        ),
      ),
      body: result == null
          ? _buildForm()
          : MovementResultView(
              result: result,
              onDone: () => Navigator.of(context).pop(true),
            ),
    );
  }

  Widget _buildForm() => FutureBuilder<List<LoteSummary>>(
    future: _lotes,
    builder: (context, snapshot) {
      if (snapshot.connectionState != ConnectionState.done) {
        return const Center(child: CircularProgressIndicator());
      }
      if (snapshot.hasError) {
        final error = snapshot.error;
        if (error is ApiException && error.statusCode == 401) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            Navigator.of(context).popUntil((route) => route.isFirst);
            widget.onUnauthorized();
          });
        }
        return _MovementError(
          message: error is ApiException
              ? error.message
              : erroCarregamento('piquetes'),
        );
      }
      final lotes = snapshot.data!;
      return SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            if (_lotesFromCacheTime != null) ...[
              OfflineCacheBanner(formattedTime: _lotesFromCacheTime!),
              const SizedBox(height: 16),
            ],
            Text(
              widget.animalIds.length == 1
                  ? 'Animal selecionado: ${widget.animalIds.single}'
                  : '${widget.animalIds.length} animais selecionados',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            const SizedBox(height: 16),
            Text(
              'Piquete de destino',
              style: Theme.of(context).textTheme.titleSmall,
            ),
            const SizedBox(height: 8),
            if (lotes.isEmpty)
              const Card(
                child: ListTile(
                  leading: Icon(Icons.info_outline),
                  title: Text('Nenhum piquete disponível.'),
                ),
              )
            else
              for (final lote in lotes) ...[
                Card(
                  child: InkWell(
                    key: ValueKey('movement-lote-${lote.id}'),
                    borderRadius: BorderRadius.circular(16),
                    onTap: () => setState(() {
                      _selectedLoteId = lote.id;
                      _error = null;
                    }),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 16,
                        vertical: 12,
                      ),
                      child: Row(
                        children: [
                          Icon(
                            _selectedLoteId == lote.id
                                ? Icons.check_circle
                                : Icons.circle_outlined,
                            color: _selectedLoteId == lote.id
                                ? Theme.of(context).colorScheme.primary
                                : null,
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  lote.nome,
                                  style: Theme.of(
                                    context,
                                  ).textTheme.titleMedium,
                                ),
                                Text(
                                  '${lote.animaisAtivos} animais ativos'
                                  '${lote.capacidadeUa == null ? '' : ' · ${lote.capacidadeUa!.toStringAsFixed(1)} UA'}',
                                ),
                              ],
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
                const SizedBox(height: 8),
              ],
            const SizedBox(height: 8),
            TextField(
              key: const ValueKey('movement-date'),
              controller: _date,
              decoration: InputDecoration(
                labelText: 'Data da movimentação',
                prefixIcon: const Icon(Icons.calendar_today_outlined),
                suffixIcon: IconButton(
                  tooltip: 'Escolher data',
                  onPressed: _pickDate,
                  icon: const Icon(Icons.edit_calendar_outlined),
                ),
              ),
            ),
            const SizedBox(height: 12),
            TextField(
              key: const ValueKey('movement-notes'),
              controller: _notes,
              maxLines: 2,
              decoration: const InputDecoration(
                labelText: 'Observações (opcional)',
                prefixIcon: Icon(Icons.notes_outlined),
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: 16),
              Semantics(
                liveRegion: true,
                child: Row(
                  children: [
                    Icon(
                      Icons.error_outline,
                      color: Theme.of(context).colorScheme.error,
                    ),
                    const SizedBox(width: 8),
                    Expanded(child: Text(_error!)),
                  ],
                ),
              ),
            ],
            const SizedBox(height: 24),
            FilledButton.icon(
              key: const ValueKey('confirm-movement'),
              onPressed: _saving || lotes.isEmpty ? null : _submit,
              icon: _saving
                  ? const SizedBox.square(
                      dimension: 20,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.swap_horiz),
              label: Text(_saving ? 'Movimentando…' : 'Confirmar movimentação'),
            ),
          ],
        ),
      );
    },
  );
}

class MovementResultView extends StatelessWidget {
  const MovementResultView({super.key, required this.result, this.onDone});

  final MovementResult result;
  final VoidCallback? onDone;

  @override
  Widget build(BuildContext context) => SafeArea(
    child: ListView(
      padding: const EdgeInsets.all(16),
      children: [
        _ResultSection(
          key: const ValueKey('movement-result-moved'),
          icon: Icons.check_circle_outline,
          title: 'Movidos (${result.movidos.length})',
          values: result.movidos,
          emptyText: 'Nenhum animal foi movido.',
          background: Theme.of(context).colorScheme.primaryContainer,
          foreground: Theme.of(context).colorScheme.onPrimaryContainer,
        ),
        const SizedBox(height: 12),
        _ResultSection(
          key: const ValueKey('movement-result-already'),
          icon: Icons.info_outline,
          title: 'Já estavam no destino (${result.jaNoDestino.length})',
          values: result.jaNoDestino,
          emptyText: 'Nenhum animal já estava no destino.',
          background: Theme.of(context).colorScheme.tertiaryContainer,
          foreground: Theme.of(context).colorScheme.onTertiaryContainer,
        ),
        const SizedBox(height: 12),
        _ResultSection(
          key: const ValueKey('movement-result-errors'),
          icon: Icons.error_outline,
          title: 'Erros (${result.erros.length})',
          values: result.erros,
          emptyText: 'Nenhum erro.',
          background: Theme.of(context).colorScheme.errorContainer,
          foreground: Theme.of(context).colorScheme.onErrorContainer,
        ),
        if (onDone != null) ...[
          const SizedBox(height: 24),
          FilledButton.icon(
            key: const ValueKey('finish-movement'),
            onPressed: onDone,
            icon: const Icon(Icons.done),
            label: const Text('Concluir'),
          ),
        ],
      ],
    ),
  );
}

class _ResultSection extends StatelessWidget {
  const _ResultSection({
    super.key,
    required this.icon,
    required this.title,
    required this.values,
    required this.emptyText,
    required this.background,
    required this.foreground,
  });

  final IconData icon;
  final String title;
  final List<String> values;
  final String emptyText;
  final Color background;
  final Color foreground;

  @override
  Widget build(BuildContext context) => Card(
    color: background,
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(icon, color: foreground),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  title,
                  style: Theme.of(
                    context,
                  ).textTheme.titleMedium?.copyWith(color: foreground),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          if (values.isEmpty)
            Text(emptyText, style: TextStyle(color: foreground))
          else
            for (final value in values)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text('• $value', style: TextStyle(color: foreground)),
              ),
        ],
      ),
    ),
  );
}

class _MovementError extends StatelessWidget {
  const _MovementError({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) => Center(
    child: Padding(
      padding: const EdgeInsets.all(24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(
            Icons.cloud_off,
            size: 48,
            color: Theme.of(context).colorScheme.error,
          ),
          const SizedBox(height: 12),
          Text(message, textAlign: TextAlign.center),
        ],
      ),
    ),
  );
}

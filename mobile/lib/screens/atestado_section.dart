import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:uuid/uuid.dart';

import '../api_client.dart';
import '../copy.dart';
import '../models.dart';
import 'animal_photo_section.dart' show compressAnimalPhoto;

/// O arquivo escolhido, antes de ser enviado.
typedef ArquivoEscolhido = ({Uint8List bytes, String nome});
typedef CapturarFoto = Future<Uint8List?> Function();
typedef EscolherArquivo = Future<ArquivoEscolhido?> Function();

const int _limiteBytes = 5 * 1024 * 1024;

Future<Uint8List?> _fotografar() async {
  final f = await ImagePicker().pickImage(source: ImageSource.camera);
  return f?.readAsBytes();
}

Future<ArquivoEscolhido?> _escolher() async {
  final r = await FilePicker.platform.pickFiles(
    type: FileType.custom,
    allowedExtensions: const ['pdf', 'jpg', 'jpeg', 'png'],
    withData: true,
  );
  final f = r?.files.single;
  if (f == null || f.bytes == null) return null;
  return (bytes: f.bytes!, nome: f.name);
}

String _kb(int bytes) => '${(bytes / 1024).ceil()} KB';

/// O atestado da vacinação contra brucelose, guardado no servidor (D4): lista os anexados, envia
/// uma foto do papel ou um arquivo (PDF, JPEG, PNG até 5 MB) e abre as imagens. Precisa de internet:
/// o arquivo não entra na fila offline. Anexar NÃO marca a vacinação como registrada no SDA.
class AtestadoSection extends StatefulWidget {
  const AtestadoSection({
    super.key,
    required this.api,
    required this.vacinacaoId,
    required this.onUnauthorized,
    this.capturarFoto,
    this.escolherArquivo,
  });

  final ApiClient api;
  final String vacinacaoId;
  final VoidCallback onUnauthorized;
  final CapturarFoto? capturarFoto;
  final EscolherArquivo? escolherArquivo;

  @override
  State<AtestadoSection> createState() => _AtestadoSectionState();
}

class _AtestadoSectionState extends State<AtestadoSection> {
  List<Evidencia> _itens = const [];
  ArquivoEscolhido? _pendente;
  // A mesma chave vai em cada reenvio do MESMO arquivo: se a resposta se perdeu, não duplica.
  String _chave = '';
  String? _erro;
  String? _sucesso;
  bool _carregando = true;
  bool _ocupado = false;

  @override
  void initState() {
    super.initState();
    _carregar();
  }

  bool _deslogou(ApiException e) {
    if (e.statusCode != 401) return false;
    widget.onUnauthorized();
    return true;
  }

  Future<void> _carregar() async {
    try {
      final itens = await widget.api.listAtestados(widget.vacinacaoId);
      if (!mounted) return;
      setState(() {
        _itens = itens;
        _carregando = false;
      });
    } on ApiException catch (e) {
      if (!mounted || _deslogou(e)) return;
      setState(() {
        _carregando = false;
        _erro = e.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _carregando = false;
        _erro = erroCarregamento('os atestados');
      });
    }
  }

  void _guardar(Uint8List bytes, String nome) {
    if (bytes.length > _limiteBytes) {
      setState(() {
        _pendente = null;
        _sucesso = null;
        _erro = 'O arquivo passa do limite de 5 MB.';
      });
      return;
    }
    setState(() {
      _pendente = (bytes: bytes, nome: nome);
      _chave = const Uuid().v4();
      _erro = null;
      _sucesso = null;
    });
  }

  Future<void> _foto() async {
    try {
      final original = await (widget.capturarFoto ?? _fotografar)();
      if (original == null || !mounted) return;
      _guardar(
        compressAnimalPhoto(original, ladoMaximo: 2000, qualidade: 85),
        'atestado.jpg',
      );
    } on FormatException catch (e) {
      if (mounted) setState(() => _erro = e.message);
    } catch (_) {
      if (mounted) {
        setState(() => _erro = 'Não foi possível abrir a câmera. Tente novamente.');
      }
    }
  }

  Future<void> _arquivo() async {
    try {
      final f = await (widget.escolherArquivo ?? _escolher)();
      if (f == null || !mounted) return;
      _guardar(f.bytes, f.nome);
    } catch (_) {
      if (mounted) {
        setState(() => _erro = 'Não foi possível abrir o arquivo. Tente novamente.');
      }
    }
  }

  Future<void> _enviar() async {
    final p = _pendente;
    if (p == null) return;
    setState(() {
      _ocupado = true;
      _erro = null;
      _sucesso = null;
    });
    try {
      final jaExistia = await widget.api.uploadAtestado(
        widget.vacinacaoId,
        bytes: p.bytes,
        filename: p.nome,
        idempotencyKey: _chave,
      );
      if (!mounted) return;
      setState(() {
        _pendente = null;
        _sucesso = jaExistia
            ? 'Esse arquivo já estava anexado.'
            : 'Atestado anexado.';
      });
      await _carregar();
    } on ApiException catch (e) {
      if (!mounted || _deslogou(e)) return;
      setState(() => _erro = '${e.message} O arquivo foi mantido para reenviar.');
    } catch (_) {
      if (mounted) {
        setState(
          () => _erro =
              'Sem conexão: o atestado precisa de internet. O arquivo foi mantido para reenviar.',
        );
      }
    } finally {
      if (mounted) setState(() => _ocupado = false);
    }
  }

  Future<void> _abrir(Evidencia e) async {
    try {
      final bytes = await widget.api.getAtestado(widget.vacinacaoId, e.id);
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        builder: (context) => Dialog(
          child: InteractiveViewer(
            child: Image.memory(bytes, key: const ValueKey('atestado-imagem')),
          ),
        ),
      );
    } on ApiException catch (error) {
      if (!mounted || _deslogou(error)) return;
      setState(() => _erro = error.message);
    } catch (_) {
      if (mounted) setState(() => _erro = erroCarregamento('o atestado'));
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = _pendente;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text('Atestado', style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: 4),
        const Text(
          'Anexar não marca a vacinação como registrada no SDA.',
        ),
        if (_carregando)
          const Padding(
            padding: EdgeInsets.all(12),
            child: Center(child: CircularProgressIndicator()),
          ),
        for (final e in _itens)
          ListTile(
            key: ValueKey('atestado-${e.id}'),
            dense: true,
            leading: Icon(e.eImagem ? Icons.image_outlined : Icons.picture_as_pdf_outlined),
            title: Text(e.nomeArquivo ?? 'sem nome'),
            subtitle: Text(
              '${_kb(e.tamanhoBytes)} · SHA-256 ${e.sha256.substring(0, 12)}…'
              '${e.eImagem ? '' : ' · PDF: abra na web para ver'}',
            ),
            onTap: e.eImagem ? () => _abrir(e) : null,
          ),
        if (_erro != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text(
              _erro!,
              key: const ValueKey('atestado-erro'),
              style: TextStyle(color: Theme.of(context).colorScheme.error),
            ),
          ),
        if (_sucesso != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text(_sucesso!, key: const ValueKey('atestado-sucesso')),
          ),
        const SizedBox(height: 8),
        Row(
          children: [
            Expanded(
              child: OutlinedButton.icon(
                key: const ValueKey('atestado-foto'),
                onPressed: _ocupado ? null : _foto,
                icon: const Icon(Icons.photo_camera_outlined),
                label: const Text('Fotografar'),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: OutlinedButton.icon(
                key: const ValueKey('atestado-arquivo'),
                onPressed: _ocupado ? null : _arquivo,
                icon: const Icon(Icons.attach_file),
                label: const Text('Arquivo'),
              ),
            ),
          ],
        ),
        if (p != null) ...[
          const SizedBox(height: 8),
          Text('Pronto para enviar: ${p.nome} (${_kb(p.bytes.length)})'),
          const SizedBox(height: 8),
          FilledButton.icon(
            key: const ValueKey('atestado-enviar'),
            onPressed: _ocupado ? null : _enviar,
            icon: const Icon(Icons.upload_outlined),
            label: Text(_ocupado ? 'Enviando…' : 'Enviar atestado'),
          ),
        ],
      ],
    );
  }
}

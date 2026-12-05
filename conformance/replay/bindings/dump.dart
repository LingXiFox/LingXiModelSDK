import 'dart:convert';
import 'dart:io';

import 'package:lingxi_model_sdk/core_bridge.dart';

/// Executes replay jobs through the Dart dart:ffi bridge.
Future<void> main(List<String> args) async {
  final document =
      jsonDecode(File(args[0]).readAsStringSync()) as Map<String, dynamic>;
  final jobs = document['jobs'] as List<dynamic>;
  final bridge = CoreBridge.shared();
  final results = <Map<String, dynamic>>[];

  for (final raw in jobs) {
    final job = raw as Map<String, dynamic>;
    final id = job['id'] as String;
    final protocol = job['protocol'] as String;
    final payload = job['payload'];
    try {
      final Object value = switch (job['kind'] as String) {
        'normalize' => bridge.normalizeResponse(protocol, payload as Map<String, dynamic>),
        'translate' => bridge.translateRequest(protocol, payload as Map<String, dynamic>),
        'stream' => bridge.normalizeStreamEvents(
            protocol, (payload as List<dynamic>).cast<Map<String, dynamic>>()),
        _ => throw ArgumentError('unknown job kind ${job['kind']}'),
      };
      results.add(<String, dynamic>{'id': id, 'ok': true, 'value': value});
    } catch (error) {
      results.add(<String, dynamic>{
        'id': id,
        'ok': false,
        'error': '${error.runtimeType}: $error',
      });
    }
  }

  stdout.write(jsonEncode(<String, dynamic>{'results': results}));
}

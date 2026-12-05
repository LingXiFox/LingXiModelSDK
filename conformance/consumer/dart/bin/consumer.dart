import 'dart:convert';
import 'dart:io';

import 'package:lingxi_model_sdk/catalog.dart';
import 'package:lingxi_model_sdk/core_bridge.dart';
import 'package:lingxi_model_sdk/native.dart';
import 'package:lingxi_model_sdk/registry.dart';
import 'package:lingxi_model_sdk/unified.dart';

/// Distribution consumer for the published Dart package. Public API only.
var failures = 0;

void check(String name, bool ok, [String detail = '']) {
  if (ok) {
    stdout.writeln('PASS $name');
  } else {
    failures++;
    stdout.writeln('FAIL $name: $detail');
  }
}

Future<void> main() async {
  final upstream = Platform.environment['LINGXI_CONSUMER_UPSTREAM'] ?? '';
  final catalogPath = Platform.environment['LINGXI_CONSUMER_CATALOG'] ?? '';
  final registryPath = Platform.environment['LINGXI_CONSUMER_REGISTRY'] ?? '';
  const protocol = 'anthropic_messages';

  try {
    final catalog = LingXiModelCatalog.decode(File(catalogPath).readAsStringSync());
    check('catalog', catalog.providers.length == 3, 'providers=${catalog.providers.length}');
  } catch (error) {
    check('catalog', false, '$error');
  }

  try {
    final registry = ProviderRegistry.fromJson(File(registryPath).readAsStringSync());
    final endpoint = registry.resolveEndpoint('anthropic', protocol);
    check('registry', registry.length >= 300 && endpoint.startsWith('https://'),
        'providers=${registry.length} base=$endpoint');
  } catch (error) {
    check('registry', false, '$error');
  }

  try {
    final raw = await NativeClient().prepareAndPost(
      protocol,
      upstream,
      'consumer-key',
      'claude-opus-5-5',
      <String, dynamic>{
        'model': 'claude-opus-5-5',
        'messages': <dynamic>[
          <String, dynamic>{'role': 'user', 'content': 'hello'}
        ],
        'max_tokens': 64,
      },
      allowInsecureHttp: true,
    );
    final content = raw['content'];
    check('native', content is List && content.isNotEmpty, 'content=$content');
  } catch (error) {
    check('native', false, '$error');
  }

  final request = <String, dynamic>{
    'model': 'claude-opus-5-5',
    'maxTokens': 64,
    'messages': <dynamic>[
      <String, dynamic>{
        'role': 'user',
        'content': <dynamic>[
          <String, dynamic>{'type': 'text', 'text': 'hello'}
        ],
      }
    ],
  };

  final unified = UnifiedClient();
  Map<String, dynamic>? response;
  try {
    response = await unified.complete(protocol, upstream, 'consumer-key', request);
    final content = response['content'];
    check('unified', content is List && content.isNotEmpty, 'content=$content');
  } catch (error) {
    check('unified', false, '$error');
  }

  try {
    final events = <Map<String, dynamic>>[];
    await for (final event
        in unified.streamStream(protocol, upstream, 'consumer-key', request)) {
      events.add(event);
    }
    final last = events.isEmpty ? '' : '${events.last['type']}';
    check('stream', events.length > 1 && last == 'message_end',
        'events=${events.length} last=$last');
  } catch (error) {
    check('stream', false, '$error');
  }

  try {
    final content = (response?['content'] as List<dynamic>?) ?? const <dynamic>[];
    final call = content.cast<Map<String, dynamic>>().where((block) => block['type'] == 'tool_call').firstOrNull;
    check('tool_call', call != null && call['id'] != null && call['name'] != null, 'call=$call');
  } catch (error) {
    check('tool_call', false, '$error');
  }

  try {
    await unified.complete(protocol, 'http://127.0.0.1:1', 'consumer-key', request);
    check('error', false, 'a refused connection produced no error');
  } catch (error) {
    check('error', true);
  }

  try {
    var seen = 0;
    await for (final _ in unified.streamStream(protocol, upstream, 'consumer-key', request)) {
      seen++;
      break; // leaving the subscription cancels the underlying session
    }
    check('cancel', seen >= 1, 'events=$seen');
  } catch (error) {
    check('cancel', false, '$error');
  }

  if (failures > 0) {
    stderr.writeln('consumer FAILED: $failures checks');
    exit(1);
  }
  stdout.writeln('consumer passed: 8 checks');
}

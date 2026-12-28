import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

/// Talks to the FastAPI service. Change the address with
/// --dart-define=API=http://127.0.0.1:8000
class Api {
  static const base = String.fromEnvironment('API', defaultValue: 'http://127.0.0.1:8000');
  final Dio _dio = Dio(BaseOptions(baseUrl: base));

  Future<List<Map<String, dynamic>>> _list(String path) async {
    final r = await _dio.get<List<dynamic>>(path);
    return r.data!.cast<Map<String, dynamic>>();
  }

  Future<List<Map<String, dynamic>>> interfaces() => _list('/interfaces');
  Future<List<Map<String, dynamic>>> downloads() => _list('/downloads');

  Future<void> start(String url, List<String> interfaces, String? sha256) =>
      _dio.post('/downloads', data: {'url': url, 'interfaces': interfaces, 'sha256': sha256});

  Future<void> pause(int id) => _dio.post('/downloads/$id/pause');
  Future<void> resume(int id) => _dio.post('/downloads/$id/resume');
  Future<void> remove(int id) => _dio.delete('/downloads/$id');

  Stream<Map<String, dynamic>> progress(int id) {
    final uri = Uri.parse('${base.replaceFirst('http', 'ws')}/ws/downloads/$id');
    return WebSocketChannel.connect(uri)
        .stream
        .map((m) => jsonDecode(m as String) as Map<String, dynamic>);
  }
}

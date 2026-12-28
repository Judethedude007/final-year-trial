import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import '../data/api.dart';

class DownloadsState {
  const DownloadsState({this.items = const [], this.interfaces = const [], this.live = const {}, this.error});

  final List<Map<String, dynamic>> items;
  final List<Map<String, dynamic>> interfaces;
  final Map<int, Map<String, dynamic>> live; // latest progress event per download
  final String? error;

  DownloadsState copyWith({
    List<Map<String, dynamic>>? items,
    List<Map<String, dynamic>>? interfaces,
    Map<int, Map<String, dynamic>>? live,
    String? error,
  }) =>
      DownloadsState(
        items: items ?? this.items,
        interfaces: interfaces ?? this.interfaces,
        live: live ?? this.live,
        error: error,
      );
}

class DownloadsCubit extends Cubit<DownloadsState> {
  DownloadsCubit(this.api) : super(const DownloadsState());

  final Api api;
  final Map<int, StreamSubscription<Map<String, dynamic>>> _streams = {};

  Future<void> load() => _guard(() async {
        emit(state.copyWith(interfaces: await api.interfaces()));
        await _refresh();
      });

  Future<void> start(String url, List<String> interfaces, String sha256) => _guard(() async {
        await api.start(url, interfaces, sha256.isEmpty ? null : sha256);
        await _refresh();
      });

  Future<void> pause(int id) => _guard(() async {
        await api.pause(id);
        await _refresh();
      });

  Future<void> resume(int id) => _guard(() async {
        await api.resume(id);
        await _streams.remove(id)?.cancel();
        await _refresh();
      });

  Future<void> remove(int id) => _guard(() async {
        await _streams.remove(id)?.cancel();
        await api.remove(id);
        await _refresh();
      });

  Future<void> _refresh() async {
    final items = await api.downloads();
    emit(state.copyWith(items: items));
    for (final d in items) {
      if (d['status'] == 'running' || d['status'] == 'queued') _watch(d['id'] as int);
    }
  }

  void _watch(int id) {
    _streams.putIfAbsent(
      id,
      () => api.progress(id).listen(
        (event) => emit(state.copyWith(live: {...state.live, id: event})),
        onError: (Object e) => emit(state.copyWith(error: '$e')),
        onDone: () {
          _streams.remove(id);
          _guard(() async => emit(state.copyWith(items: await api.downloads())));
        },
      ),
    );
  }

  Future<void> _guard(Future<void> Function() action) async {
    try {
      await action();
    } on DioException catch (e) {
      final data = e.response?.data;
      final detail = data is Map ? data['detail'] : null;
      emit(state.copyWith(error: detail is String ? detail : e.message ?? 'request failed'));
    }
  }

  @override
  Future<void> close() async {
    for (final s in _streams.values.toList()) {
      await s.cancel();
    }
    return super.close();
  }
}

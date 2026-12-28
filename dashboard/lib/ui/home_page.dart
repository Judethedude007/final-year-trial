import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import '../bloc/downloads_cubit.dart';

String mbit(num bytesPerSecond) => '${(bytesPerSecond * 8 / 1e6).toStringAsFixed(1)} Mbit/s';

class HomePage extends StatefulWidget {
  const HomePage({super.key});

  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  final _url = TextEditingController();
  final _sha = TextEditingController();
  final Set<String> _chosen = {'default'};

  @override
  void dispose() {
    _url.dispose();
    _sha.dispose();
    super.dispose();
  }

  void _toggle(String name, bool selected) => setState(() {
        if (!selected) {
          _chosen.remove(name);
          return;
        }
        // "default" cannot be mixed with real interfaces.
        if (name == 'default') _chosen.clear();
        _chosen.remove('default');
        _chosen.add(name);
      });

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('MIDPD')),
      body: BlocBuilder<DownloadsCubit, DownloadsState>(
        builder: (context, state) {
          final cubit = context.read<DownloadsCubit>();
          final names = ['default', ...state.interfaces.map((i) => i['name'] as String)];
          return ListView(
            padding: const EdgeInsets.all(16),
            children: [
              TextField(controller: _url, decoration: const InputDecoration(labelText: 'Download link')),
              TextField(controller: _sha, decoration: const InputDecoration(labelText: 'SHA-256 (optional)')),
              const SizedBox(height: 8),
              Wrap(spacing: 8, children: [
                for (final n in names)
                  FilterChip(label: Text(n), selected: _chosen.contains(n), onSelected: (s) => _toggle(n, s)),
              ]),
              const SizedBox(height: 8),
              Align(
                alignment: Alignment.centerLeft,
                child: FilledButton(
                  onPressed: () => cubit.start(_url.text.trim(), _chosen.toList(), _sha.text.trim()),
                  child: const Text('Start download'),
                ),
              ),
              if (state.error != null)
                Text(state.error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
              for (final d in state.items) _DownloadCard(item: d, live: state.live[d['id']]),
            ],
          );
        },
      ),
    );
  }
}

class _DownloadCard extends StatelessWidget {
  const _DownloadCard({required this.item, this.live});

  final Map<String, dynamic> item;
  final Map<String, dynamic>? live;

  @override
  Widget build(BuildContext context) {
    final cubit = context.read<DownloadsCubit>();
    final id = item['id'] as int;
    final status = item['status'] as String;
    final total = (live?['total_size'] ?? item['total_size'] ?? 0) as num;
    final done = status == 'completed' ? total : (live?['bytes_done'] ?? 0) as num;
    final links = (live?['interfaces'] ?? <String, dynamic>{}) as Map<String, dynamic>;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('#$id ${(item['output'] as String).split('/').last}  ($status)'),
          const SizedBox(height: 6),
          LinearProgressIndicator(value: total > 0 ? done / total : 0),
          for (final e in links.entries)
            Text('${e.key}: ${mbit(e.value['speed'] as num)}, '
                '${((e.value['bytes'] as num) / 1e6).toStringAsFixed(1)} MB'),
          if (item['error'] != null) Text(item['error'] as String),
          Row(children: [
            if (status == 'running') TextButton(onPressed: () => cubit.pause(id), child: const Text('Pause')),
            if (status == 'paused' || status == 'failed')
              TextButton(onPressed: () => cubit.resume(id), child: const Text('Resume')),
            TextButton(onPressed: () => cubit.remove(id), child: const Text('Remove')),
          ]),
        ]),
      ),
    );
  }
}

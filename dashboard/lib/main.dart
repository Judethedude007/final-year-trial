import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'bloc/downloads_cubit.dart';
import 'data/api.dart';
import 'ui/home_page.dart';

void main() => runApp(
      BlocProvider(
        create: (_) => DownloadsCubit(Api())..load(),
        child: MaterialApp(
          title: 'MIDPD',
          theme: ThemeData(colorSchemeSeed: Colors.indigo),
          home: const HomePage(),
        ),
      ),
    );

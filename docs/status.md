# Status against the Phase I report

| Requirement | State |
| --- | --- |
| FR1 accept link and output | Done (CLI takes a path; API saves into its download folder) |
| FR2 list and choose interfaces | Done (IPv4) |
| FR3 check ranges, size, validators | Done |
| FR4 non-overlapping segments | Done, tested |
| FR5 parallel download per interface | Done, tested on virtual links |
| FR6 measure speed, move work | Done, tested |
| FR7 save, pause, resume, recover | Done, tested including a killed process |
| FR8 verify and re-download | Done. Repair needs a published SHA-256 |
| FR9 single-connection fallback | Done (restarts from zero if interrupted) |
| FR10 live dashboard | Browser dashboard served and reachable in tests, not tried in a real browser. Flutter not compiled |

## Differences from the report
- aiofiles is not used: `os.pwrite` writes at an offset directly.
- Source-based routing uses `testbed/routing.sh` (iproute2), not pyroute2.
- Test server is a small Python server with built-in shaping, not nginx.
- DELETE removes partial data; a finished file is kept.

## Still to do
- Test on real Wi-Fi, Ethernet and hotspot.
- Repeat all benchmarks on your hardware, five runs each. Add file sizes of 100 MB, 1 GB and 4 GB.
- Delay is only emulated with the server shaper, or with tc where `netem` exists.
- Report CPU and memory use, and Wireshark captures.
- Helper devices are a future extension and are not built.

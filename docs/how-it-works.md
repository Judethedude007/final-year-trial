# How it works

Read the files in this order.

| File | What it does |
| --- | --- |
| `midpd/probe.py` | Asks for one byte. A 206 reply proves ranges work and gives the size. |
| `midpd/planner.py` | Cuts the file into pieces that do not overlap. |
| `midpd/interfaces.py` | Binds each socket to an interface before it connects. |
| `midpd/scheduler.py` | Workers, speed estimate, stall detection, work stealing. |
| `midpd/store.py` | SQLite tables used to resume. |
| `midpd/verifier.py` | SHA-256 check and repair. |
| `midpd/engine.py` | Joins the steps into one download. |
| `midpd/api.py`, `midpd/cli.py` | The two ways to use it. |

## Ideas worth being able to explain

- **Why stealing is safe:** asyncio runs one piece of code at a time, so lowering a segment's end
  cannot happen halfway through a write.
- **Speed estimate:** `speed = 0.3 * newest + 0.7 * old`, which smooths out jumps.
- **Who to steal from:** the worker that would finish last (remaining / speed). It keeps a share
  in proportion to its speed. A worker that has gone quiet keeps nothing.
- **A dead link:** it is marked suspect and only one worker probes it.
- **Resume:** data is flushed to disk first, then offsets are saved, so the database never
  claims bytes that were lost.
- **Changed file:** `If-Range` makes the server send the whole new file (200) instead of a range.

## A bug worth telling in an interview

The first version set the interface with httpx's `socket_options`. Those are applied after the
connection is made, so the second link never carried data. The fix was to create the socket,
bind it, and only then connect (`BoundBackend` in `interfaces.py`). The test
`test_socket_is_bound_before_connect` stops it coming back.

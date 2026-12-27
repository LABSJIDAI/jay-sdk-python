# Line status

A tool: Jay asks it for the state of a production line while it answers a colleague. The lines in `tools.py` are
made up.

Install the package:

```sh
pip install "jay-sdk[cli]"
```

`jay login`, then try it from your laptop:

```sh
jay dev tools.py                            # in one terminal
jay call line_status '{"line": "L1"}'       # in another
```

For colleagues it runs on a paired server, and the company's owner approves it: [Tools](../../docs/tools.md).

The test needs no key and no Jay: `pytest` from the repository's folder.

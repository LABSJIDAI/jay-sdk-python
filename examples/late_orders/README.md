# Late orders

Reads yesterday's late orders from Jay by an approved query, writes them to `late.csv`, and
tells Jay that it ran and how many it found.

Only want the file? In `main.py` delete the `with jay.track(PROGRAM) as tracked:` line and the
`tracked.note` line, and dedent what was between them. No report key is needed then.

Install the package:

```sh
pip install "jay-sdk[cli]"
```

To run it:

1. Pair the machine: `jay login` on a laptop; on a server a code made with `--run --live`
   (without `--live` it gets made-up rows alone; [Laptops and servers](../../docs/pairing.md)).
2. In Jay, add the program and make a report key for it. Set `JAY_REPORT_KEY`.
3. In `main.py`, put your program's name in `PROGRAM` and your query's key in `QUERY`. Its
   date parameter is `day`; change that in `run` if yours has another name.

```sh
python main.py
```

Where Jay gives made-up rows (a `test` server always gets them), `late.csv` is not written
and the program ends with 1. If Jay asks the program to stop, nothing is read or written.

The test needs no key and no Jay: `pytest` from the repository's folder.

# Contributing to Floorplan CAD

Thanks for helping. Bug reports, drawings that don't import well, building rules and code are all welcome.

## Reporting a problem

[Open an issue](https://github.com/jainsanil18/floorplan-cad/issues/new/choose) and pick a form:

- **Bug report:** something broke or gave a wrong result.
- **Drawing didn't import right:** attach the DXF. Drawings vary a lot, so real examples are the most useful thing you can give.
- **Feature idea:** something it should do, or a building rule it should check.

Everything on GitHub is public. Don't post a client's drawings, names or addresses: remove them first, or redraw just the part that goes wrong.

## Setting up

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```
git clone https://github.com/jainsanil18/floorplan-cad.git
cd floorplan-cad
uv sync
uv run pytest -n auto
```

`-n auto` runs the tests in parallel; drop it to run them one at a time.

Try your change without Claude, from the command line:

```
uv run floorplan validate examples/two-bed-flat.json
uv run floorplan export examples/two-bed-flat.json -o plan.dxf --png plan.png
uv run floorplan export3d examples/two-bed-flat.json --html v.html --cut 1400
```

Or with Claude: `uv run floorplan-cad install-claude` adds your copy to Claude Desktop. Restart Claude Desktop after each change.

## Where things are

| Path | What it is |
| --- | --- |
| `floorplan/model.py`, `geometry2d.py`, `wallplan.py` | The plan: rooms, walls, doors, windows |
| `floorplan/rules.py`, `floorplan/rules/` | The building rules and their defaults |
| `floorplan/validate.py` | The rule check |
| `floorplan/importer.py` | Reading an architect's DXF |
| `floorplan/export.py`, `cad3d.py`, `ifc_export.py`, `model3d.py` | DXF, 3D DXF, IFC and GLB output |
| `floorplan/server.py` | The tools Claude gets (MCP server) |
| `floorplan/studio/`, `floorplan/viewer/` | The app's pages and the 3D viewer |
| `packaging/`, `scripts/` | The Windows and Mac builds |
| `tests/` | Tests, including made-up architect drawings (`architect_dxf.py`, `wall_dxf.py`) |

## Making a pull request

1. Fork the repo and make a branch: `fix/door-swing`, `feat/parking-rule`.
2. Keep it to one change, with a test for it.
3. Run `uv run pytest -n auto`.
4. Open the pull request and fill in the form.

For anything big, such as a new export format or a new kind of room, open an issue first so we can agree on the approach.

### Building rules

A new rule needs its source: the code, edition and clause (for example NBC 2016, Part 3). Put the default in `floorplan/rules/default.yaml` and a test that a plan breaking it gets flagged.

### Text read or written to files

Always pass `encoding="utf-8"`: without it, Windows uses cp1252 and turns "m²" into "mÂ²". To catch any you missed, run the tests with `PYTHONWARNDEFAULTENCODING=1` set; then a text read or write without `encoding=` fails the tests.

## License

Floorplan CAD is licensed under the [Apache License 2.0](LICENSE). By opening a pull request, you agree that your contribution is licensed under it too (section 5 of the license). You keep the copyright in your own work.

If you add a dependency, run `uv run --group build python scripts/make_notices.py` and commit the updated THIRD-PARTY-NOTICES.txt.

# Capability benchmark: v0.3.5 → now

Each row is a probe that drives the MCP tools as Claude does and checks the result (DXF, 3D model, PDF).
✅ works, ❌ runs but comes out wrong or crashes, — the tool or parameter doesn't exist.

**v0.3.5: 4/29  ·  now: 27/29**


## Core

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| A furnished-free house: rooms, doors, windows, rule check, clean DXF | ✅ | ✅ | 119 entities |
| Two storeys with a staircase | ✅ | ✅ |  |
| 3D files: GLB and IFC | ✅ | ✅ |  |

## Drawings

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| Columns and a structural grid with bubbles | — | ✅ |  |
| Door and window schedules, quantities | — | ✅ |  |
| Elevations (all four sides) | — | ✅ |  |
| A section through the building | — | ✅ |  |
| Site rules: setbacks, FSI, coverage | ❌ | ✅ |  |

## Dimensions

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| Dimension strings on all four sides | ❌ | ✅ | 80 dimensions |
| Opening set-out (window jambs dimensioned) | ❌ | ✅ |  |
| Level marks and plinth (FFL ±0.000, GL) | ❌ | ✅ |  |
| Height dimensions on elevations | — | ✅ |  |
| Claude's own dimension that follows a window | — | ✅ |  |

## Presentation

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| Rendered elevation: tones and 45° shadows | — | ✅ |  |
| Sun study: sun path shadows by the hour | — | ✅ | 09:00 alt 29°, 12:00 alt 48°, 15:00 alt 28° |
| Presentation plan: floor finishes, shadows, no clutter | — | ❌ | ToolError: style is line (the usual drawing) or render (elevations and sections in colour, with shadows) |
| Presentation sheet as PDF (plan, elevations, section, 3D) | — | ❌ | ToolError: elevations and sections export as DXF |

## Geometry

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| A room of any outline (a polygon) | — | ✅ |  |
| A window on an angled wall | — | ✅ |  |
| A door in an angled wall between two rooms | — | ✅ |  |
| A gable roof | — | ✅ |  |
| A hip roof | — | ✅ |  |
| A curved wall | — | ✅ |  |
| A window in a curved wall | — | ✅ |  |
| A spiral stair | ❌ | ✅ |  |
| A stair with winders | — | ✅ |  |
| A ramp | — | ✅ |  |
| A lift through the storeys | — | ✅ |  |

## Speed

| Capability | v0.3.5 | now | Notes |
|---|:-:|:-:|---|
| A 24-room, two-storey plan: build, check, DXF, 3D, elevations | ✅ | ✅ | plan + 3D 0.64 s (no elevations) → plan + 3D 0.88 s, elevations 0.70 s |


The two probes still failing (a presentation plan, a PDF sheet) were set aside on purpose for this round.
Run it yourself: `python bench/capabilities.py run --label now --out now.json`, then `compare` two runs.

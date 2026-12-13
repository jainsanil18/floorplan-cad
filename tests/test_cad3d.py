"""The 3D model as a CAD file: a DXF with a MESH per part that AutoCAD and BricsCAD open in 3D."""

import io

import ezdxf
import numpy as np
import pytest

from floorplan import cad3d
from floorplan.model import Plan
from floorplan.model3d import build_model3d
from floorplan.render3d import export_glb
from floorplan.rules import load_rules
from floorplan.session import PlanSession

from test_engine import EXAMPLE, HOUSE


def _meshes(doc):
    return doc.modelspace().query("MESH")


def _bounds(meshes):
    v = np.array([p for m in meshes for p in m.vertices])
    return np.array([v.min(axis=0), v.max(axis=0)])


@pytest.fixture(scope="module")
def house():
    plan, rules = Plan.load(HOUSE), load_rules()
    return plan, rules, build_model3d(plan, rules)


def test_every_part_becomes_a_mesh_in_millimetres(house):
    plan, _rules, model = house
    doc = cad3d.model_doc(model, plan.name)
    meshes = _meshes(doc)
    parts = [p for p in model.parts if len(p.mesh.faces)]
    assert len(meshes) == len(parts)
    assert np.allclose(_bounds(meshes), model.bounds, atol=0.5)  # the same coordinates as the 2D drawing
    assert doc.header["$INSUNITS"] == 4 and doc.dxfversion >= "AC1024"  # mm; MESH needs R2010 or newer
    first = meshes[0]
    assert len(first.vertices) == len(parts[0].mesh.vertices) and len(first.faces) == len(parts[0].mesh.faces)
    assert not doc.audit().has_errors


def test_layers_per_storey_and_kind_with_colours(house):
    plan, _rules, model = house
    doc = cad3d.model_doc(model, plan.name)
    layers = {m.dxf.layer for m in _meshes(doc)}
    assert {"3D-GROUND-FLOOR-WALL", "3D-FIRST-FLOOR-WALL", "3D-GROUND-FLOOR-STAIR"} <= layers
    glass = [m for m in _meshes(doc) if m.dxf.layer.endswith("-GLASS")]
    assert glass and all(0 < m.transparency < 1 for m in glass)  # see-through
    parts = [p for p in model.parts if len(p.mesh.faces)]
    assert [m.rgb for m in _meshes(doc)] == [tuple(p.rgba[:3]) for p in parts]  # each part keeps its colour
    one_storey = build_model3d(Plan.load(EXAMPLE), load_rules())
    assert {m.dxf.layer for m in _meshes(cad3d.model_doc(one_storey))} >= {"3D-WALL", "3D-FLOOR"}  # no storey part


def test_layer_names_are_legal():
    assert cad3d._layer_name("3D", "Mezz: <a/b>", "wall") == "3D-MEZZ-A-B-WALL"
    assert cad3d._layer_name("", "") == "3D"


def test_a_glb_converts_back_to_the_same_place(house, tmp_path):
    _plan, rules, model = house
    glb = export_glb(model, tmp_path / "house.glb", rules)
    doc = cad3d.glb_doc(glb)
    meshes = _meshes(doc)
    assert len(meshes) == len([p for p in model.parts if len(p.mesh.faces)])
    assert np.allclose(_bounds(meshes), model.bounds, atol=0.5)  # y-up metres back to z-up millimetres
    # a GLB names each part after its material (clear_glass) or kind (glass): glass stays see-through either way
    assert any("GLASS" in m.dxf.layer and m.transparency > 0 for m in meshes)
    assert not doc.audit().has_errors


def test_dxf_bytes_read_back(house):
    plan, _rules, model = house
    data = cad3d.dxf_bytes(cad3d.model_doc(model, plan.name))
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    assert len(_meshes(doc)) == len(_meshes(cad3d.model_doc(model)))


def test_claude_and_the_command_line_write_it(tmp_path):
    s = PlanSession(workdir=tmp_path)
    s.open_plan(str(HOUSE))
    out = s.export_3d("dxf", force=True)
    assert out["exported"] and out["file"].endswith("-3d.dxf")
    assert len(_meshes(ezdxf.readfile(out["file"]))) > 10

    from floorplan.cli import main

    dst = tmp_path / "cli-3d.dxf"
    assert main(["export3d", str(HOUSE), "--dxf", str(dst)]) == 0
    assert len(_meshes(ezdxf.readfile(dst))) > 10
    with pytest.raises(ValueError, match="html, glb, ifc or dxf"):
        s.export_3d("stl")

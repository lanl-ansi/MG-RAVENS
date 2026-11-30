import json
from pathlib import Path

import pytest
from rdflib import Literal, RDF

from ravens.schema import SchemaTemplate
from ravens.xml import DssExport, RavensImport
from ravens.xml.graph import RDFGraph


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture(scope="module")
def feeder(tmp_path_factory):
    script = tmp_path_factory.mktemp("opendss") / "test.dss"
    script.write_text(
        f'Redirect "{EXAMPLES / "IEEE13_Assets.dss"}"\n'
        "New Load.explicit bus1=645.2.0 phases=1 conn=wye\n"
        "New Load.trailing bus1=645.2. phases=1 conn=wye\n"
        "New Load.floating bus1=645.2.4 phases=1 conn=wye\n"
        "New Load.disabled bus1=645.2 phases=1 conn=wye enabled=no\n"
        "New Load.delta bus1=645.2.0 phases=1 conn=delta\n"
        "New Load.three bus1=675 phases=3 conn=wye\n"
        "New LineSpacing.dual nconds=3 nphases=1 units=ft x=[0 1 2] h=[29 24 24]\n"
        "New Line.dual bus1=684.3 bus2=611.3 phases=1 spacing=dual "
        "wires=[ACSR_1/0 ACSR_4/0 CU_1/0] length=10 units=ft\n"
        "New Line.bare bus1=684 bus2=652 phases=1 geometry=607 length=1 units=ft\n"
        "New LineGeometry.connected nconds=2 nphases=1 reduce=no\n"
        "~ cond=1 wire=ACSR_1/0 x=0 h=29 units=ft\n"
        "~ cond=2 wire=CU_1/0 x=1 h=24 units=ft\n"
        "New Line.connected bus1=684.1.4 bus2=652.1.4 geometry=connected length=1 units=ft\n"
    )
    return DssExport(script)


def named(export, kind, name):
    return next(node for node in export.graph.subjects(RDF.type, export.cim[kind])
                if export.graph.value(node, export.cim["IdentifiedObject.name"]) == Literal(name))


def test_wye_load_grounding(feeder):
    for name, grounded in {"645": True, "explicit": True, "trailing": True, "floating": False,
                           "disabled": True, "delta": False, "three": True}.items():
        load = named(feeder, "EnergyConsumer", name)
        value = feeder.graph.value(load, feeder.cim["EnergyConsumer.grounded"])
        assert str(value) == str(grounded).lower(), name


@pytest.mark.parametrize(("line", "expected", "terminal_phases"), [
    ("684652", [("A", "ts_1/0"), ("N", "cu_1/0")], "A"),
    ("684611", [("C", "acsr_1/0"), ("N", "acsr_1/0")], "C"),
    ("dual", [("C", "acsr_1/0"), ("N", "acsr_4/0"), ("N", "cu_1/0")], "C"),
    ("bare", [("A", "ts_1/0"), ("N", "cu_1/0")], "A"),
    ("connected", [("A", "acsr_1/0"), ("N", "cu_1/0")], "AN"),
    ("692675", [("A", "cn_250"), ("B", "cn_250"), ("C", "cn_250")], "ABC"),
])
def test_line_conductors_and_terminals(feeder, line, expected, terminal_phases):
    graph, cim = feeder.graph, feeder.cim
    segment = named(feeder, "ACLineSegment", line)
    records = sorted(graph.subjects(cim["ACLineSegmentPhase.ACLineSegment"], segment),
                     key=lambda node: int(graph.value(node, cim["ACLineSegmentPhase.sequenceNumber"])))
    assert len(records) == len(expected)
    for index, (record, (phase, wire_name)) in enumerate(zip(records, expected), start=1):
        assert int(graph.value(record, cim["ACLineSegmentPhase.sequenceNumber"])) == index
        assert graph.value(record, cim["ACLineSegmentPhase.phase"]) == cim[f"SinglePhaseKind.{phase}"]
        wire = graph.value(record, cim["PowerSystemResource.AssetDatasheet"])
        assert str(graph.value(wire, cim["WireInfo.sizeDescription"])) == wire_name
    assert len({graph.value(r, cim["IdentifiedObject.name"]) for r in records}) == len(records)
    terminals = list(graph.subjects(cim["Terminal.ConductingEquipment"], segment))
    assert len(terminals) == 2
    assert all(graph.value(t, cim["Terminal.phases"]) == cim[f"PhaseCode.{terminal_phases}"] for t in terminals)


def test_published_ieee13_matches_opendss(feeder):
    saved = RDFGraph(EXAMPLES / "IEEE13_Assets.xml")
    doc = json.loads((EXAMPLES / "IEEE13_Assets.json").read_text())
    equipment = doc["PowerSystemResource"]["Equipment"]["ConductingEquipment"]
    for name, load in equipment["EnergyConnection"]["EnergyConsumer"].items():
        for export in (feeder, saved):
            rdf_load = named(export, "EnergyConsumer", name)
            value = export.graph.value(rdf_load, export.cim["EnergyConsumer.grounded"])
            assert str(value) == str(load["EnergyConsumer.grounded"]).lower(), name
    for name, line in equipment["Conductor"]["ACLineSegment"].items():
        expected = {}
        for phase in line["ACLineSegment.ACLineSegmentPhase"]:
            if phase["ACLineSegmentPhase.phase"] == "SinglePhaseKind.N":
                ref = phase["PowerSystemResource.AssetDatasheet"].split("::")[1].strip("'")
                wire = doc["AssetInfo"]["WireInfo"][ref]
                expected[phase["ACLineSegmentPhase.sequenceNumber"]] = wire["WireInfo.sizeDescription"]
        for export in (feeder, saved):
            graph, cim = export.graph, export.cim
            segment = named(export, "ACLineSegment", name)
            wires = {}
            for record in graph.subjects(cim["ACLineSegmentPhase.ACLineSegment"], segment):
                if graph.value(record, cim["ACLineSegmentPhase.phase"]) == cim["SinglePhaseKind.N"]:
                    wire = graph.value(record, cim["PowerSystemResource.AssetDatasheet"])
                    seq = int(graph.value(record, cim["ACLineSegmentPhase.sequenceNumber"]))
                    wires[seq] = str(graph.value(wire, cim["WireInfo.sizeDescription"]))
            assert wires == expected, name


def test_ieee13_example_json_template():
    source = DssExport(EXAMPLES / "IEEE13_Assets.dss")
    doc = RavensImport(source, schema_template=SchemaTemplate(source="hand")).data
    equipment = doc["PowerSystemResource"]["Equipment"]["ConductingEquipment"]
    loads = equipment["EnergyConnection"]["EnergyConsumer"]
    assert len(loads) == 15
    assert sum(load["EnergyConsumer.grounded"] for load in loads.values()) == 12
    lines = equipment["Conductor"]["ACLineSegment"]
    neutrals = {name: phase for name, line in lines.items() for phase in line["ACLineSegment.ACLineSegmentPhase"]
                if phase["ACLineSegmentPhase.phase"] == "SinglePhaseKind.N"}
    assert len(neutrals) == 9
    assert neutrals["684652"]["PowerSystemResource.AssetDatasheet"] == "OverheadWireInfo::'cu_1/0'"
    copper = doc["AssetInfo"]["WireInfo"]["cu_1/0"]
    assert copper["WireInfo.material"] == "WireMaterialKind.copper"
    assert copper["WireInfo.rAC25"] == pytest.approx(0.607 / 1609.344, rel=1e-12)

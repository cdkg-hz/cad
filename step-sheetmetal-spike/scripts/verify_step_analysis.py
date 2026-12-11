"""Cross-check a parts.json against the STEP/AP203 occurrence graph."""

import argparse
from collections import Counter, defaultdict
from hashlib import file_digest
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_tools"))
from step_bom2 import Model


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(source, output):
    require(output.is_file(), f"analysis output is missing: {output}")
    data = json.loads(output.read_text(encoding="utf-8"))
    with source.open("rb") as stream:
        require(data["source"]["sha256"] == file_digest(stream, "sha256").hexdigest(), "STEP SHA-256 mismatch")

    model = Model(source)
    children = defaultdict(list)
    for parent, child in model.nauo:
        children[parent].append(child)
    referenced = {child for _, child in model.nauo}
    defined_parts = set(model.def2rep).intersection(model.pd2form)
    roots = sorted((set(children) | defined_parts) - referenced)

    expected_quantities = Counter()
    expected_assemblies = 0

    def source_tree(definition_id, ancestors=()):
        nonlocal expected_assemblies
        require(definition_id not in ancestors, "cycle in STEP assembly relations")
        if definition_id in children:
            expected_assemblies += 1
            subtrees = [source_tree(child, (*ancestors, definition_id)) for child in children[definition_id]]
            return ("assembly", tuple(sorted(subtrees)))
        expected_quantities[definition_id] += 1
        return ("part", model.pd_name(definition_id))

    expected_tree = sorted(source_tree(root) for root in roots)
    require(expected_quantities, "source checker found no STEP leaves")

    parts = {part["part_id"]: part for part in data["parts"]}
    require(len(parts) == len(data["parts"]), "duplicated part_id in parts table")
    by_part = defaultdict(list)
    instance_ids = set()
    assemblies = 0

    def imported_tree(node):
        nonlocal assemblies
        occurrence = node["instance_id"]
        require(occurrence not in instance_ids, f"duplicate occurrence ID {occurrence}")
        instance_ids.add(occurrence)
        if node["kind"] == "assembly":
            assemblies += 1
            require("part_id" not in node, f"assembly included as a part: {occurrence}")
            return ("assembly", tuple(sorted(imported_tree(child) for child in node["children"])))
        require(node["kind"] == "part", f"unknown node kind at {occurrence}")
        part = parts[node["part_id"]]
        by_part[part["part_id"]].append(occurrence)
        return ("part", part["part_name"])

    actual_tree = sorted(imported_tree(root) for root in data["assembly_tree"])
    require(actual_tree == expected_tree, "FreeCAD leaf names or assembly nesting differ from STEP source")
    require(set(parts) == set(by_part), "part table and tree leaf definitions differ")
    actual_quantities = Counter((part["part_name"], part["quantity"]) for part in parts.values())
    source_quantities = Counter((model.pd_name(key), count) for key, count in expected_quantities.items())
    require(actual_quantities == source_quantities, "part quantities differ from STEP definitions")

    for part_id, part in parts.items():
        require(part["instance_ids"] == by_part[part_id], f"instance IDs differ: {part_id}")
        require(part["quantity"] == len(by_part[part_id]), f"wrong quantity: {part_id}")
        types = part["geometry_types"]
        require(sum(types["face_surfaces"].values()) == part["face_count"], f"surface count mismatch: {part_id}")
        require(sum(types["edge_curves"].values()) == part["edge_count"], f"curve count mismatch: {part_id}")
        require(all(isinstance(part[key], int) and part[key] >= 0 for key in
                    ("solid_count", "face_count", "edge_count", "vertex_count")), f"invalid topology counts: {part_id}")
        box = part["bounding_box"]
        if part["import_status"] != "missing_geometry":
            require(box and all(length >= 0 for length in box["size"]), f"missing or invalid bounding box: {part_id}")

    summary = data["summary"]
    require(summary["part_instance_count"] == expected_quantities.total(), "total leaf count differs")
    require(summary["unique_part_count"] == len(expected_quantities), "definition count differs")
    require(summary["assembly_instance_count"] == assemblies == expected_assemblies, "assembly count differs")
    print(f"PASS {source.name}")
    print(f"STEP relationships={len(model.nauo)}, roots={len(roots)}, assemblies={assemblies}, "
          f"part definitions={len(parts)}, instances={expected_quantities.total()}")
    print(f"Quantity histogram (quantity: definitions)={dict(sorted(Counter(expected_quantities.values()).items()))}")
    print("Assembly nesting, per-definition quantities, non-duplication, topology totals and bounding boxes matched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("parts_json", type=Path)
    args = parser.parse_args()
    try:
        verify(args.source, args.parts_json)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"FAIL {error}\n")


if __name__ == "__main__":
    main()

"""Test conversion of F Prime range and vector types

Copyright (c) 2026 LeStarch. All rights reserved.

This software is Licensed under the Apache 2.0 License. See LICENSE for details.
"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from fprime_xtce.type_converter import convert_range_type, convert_type_definitions
from fprime_xtce.utilities import name_range_types, range_type_name
from fprime_xtce.vectors import VectorAnalysis, expand_vectors
from fprime_xtce.xtce import validate_xtce

XTCE_NS = "{http://www.omg.org/spec/XTCE/20180204}"

U8 = {"name": "U8", "kind": "integer", "size": 8, "signed": False}
I16 = {"name": "I16", "kind": "integer", "size": 16, "signed": True}
U16 = {"name": "U16", "kind": "integer", "size": 16, "signed": False}
U64 = {"name": "U64", "kind": "integer", "size": 64, "signed": False}
F32 = {"name": "F32", "kind": "float", "size": 32}


def range_type(name, base_type, lower=None, upper=None):
    """Build a range type descriptor from (value, inclusive) bounds"""
    descriptor = {"name": name, "kind": "range", "baseType": base_type}
    for key, bound in (("lowerBound", lower), ("upperBound", upper)):
        if bound is not None:
            descriptor[key] = {"value": bound[0], "inclusive": bound[1]}
    return descriptor


def identifier(name):
    """Build a qualified identifier type descriptor"""
    return {"name": name, "kind": "qualifiedIdentifier"}


def vector(name, element_type, max_size, length_type=None):
    """Build a vector type definition"""
    return {
        "kind": "vector",
        "qualifiedName": name,
        "maxSize": max_size,
        "elementType": element_type,
        "lengthRepresentationType": length_type or identifier("FwSizeStoreType"),
        "default": [],
        "annotation": f"Vector {name}",
    }


def percent():
    """Range type shared by several tests"""
    return range_type("U8 in [0, 100]", U8, (0, True), (100, True))


def build_dictionary():
    """Add range and vector types, and users of them, to the simple test dictionary"""
    with open(Path(__file__).parent / "data" / "SimpleTestDictionary.json") as file_handle:
        dictionary = json.load(file_handle)
    dictionary["typeDefinitions"] += [
        {"kind": "alias", "qualifiedName": "FwSizeStoreType", "type": U16, "underlyingType": U16},
        {"kind": "alias", "qualifiedName": "Rv.Percent", "type": percent(), "underlyingType": percent()},
        {"kind": "array", "qualifiedName": "Rv.Percents", "size": 3, "elementType": percent(), "default": [0, 0, 0]},
        {"kind": "struct", "qualifiedName": "Rv.Limits", "default": {"percent": 0, "level": 0}, "members": {
            "percent": {"type": percent(), "index": 0},
            "level": {"type": range_type("I16 in [-10, 10)", I16, (-10, True), (10, False)), "index": 1},
        }},
        vector("Rv.Bytes", U8, 4),
        vector("Rv.Duties", range_type("F32 in [0.0, 1.0]", F32, (0.0, True), (1.0, True)), 3, U8),
        {"kind": "alias", "qualifiedName": "Rv.BytesAlias", "type": identifier("Rv.Bytes"),
         "underlyingType": identifier("Rv.Bytes")},
        {"kind": "struct", "qualifiedName": "Rv.Holder", "default": {"bytes": []}, "members": {
            "bytes": {"type": identifier("Rv.Bytes"), "index": 0},
        }},
        vector("Rv.Nested", identifier("Rv.Bytes"), 2),
    ]
    dictionary["telemetryChannels"] += [
        {"name": "Rv.comp.Percent", "type": percent(), "id": 500, "telemetryUpdate": "always"},
        {"name": "Rv.comp.Gain", "type": range_type("F32 in (0.0, 10.5]", F32, (0.0, False), (10.5, True)), "id": 501,
         "telemetryUpdate": "always"},
        {"name": "Rv.comp.Limits", "type": identifier("Rv.Limits"), "id": 502, "telemetryUpdate": "always"},
        {"name": "Rv.comp.Bytes", "type": identifier("Rv.Bytes"), "id": 503, "telemetryUpdate": "always"},
        {"name": "Rv.comp.Duties", "type": identifier("Rv.Duties"), "id": 504, "telemetryUpdate": "always"},
        {"name": "Rv.comp.Holder", "type": identifier("Rv.Holder"), "id": 505, "telemetryUpdate": "always"},
    ]
    dictionary["telemetryPacketSets"] = [{"name": "Packets", "omitted": [], "members": [
        {"name": "Rv.Packet", "id": 1, "group": 1,
         "members": ["Rv.comp.Percent", "Rv.comp.Bytes", "Rv.comp.Holder", "Rv.comp.Duties"]},
    ]}]
    dictionary["events"] += [
        {"name": "Rv.comp.BytesSet", "id": 600, "severity": "ACTIVITY_HI", "format": "{}",
         "formalParams": [{"name": "values", "type": identifier("Rv.BytesAlias")}]},
        {"name": "Rv.comp.NestedSet", "id": 601, "severity": "ACTIVITY_HI", "format": "{}",
         "formalParams": [{"name": "values", "type": identifier("Rv.Nested")}]},
    ]
    dictionary["commands"] += [
        {"name": "Rv.comp.SET_RANGES", "opcode": 700, "commandKind": "async", "formalParams": [
            {"name": "percent", "type": percent()},
            {"name": "level", "type": range_type("I16 in [-10, 10)", I16, (-10, True), (10, False))},
            {"name": "gain", "type": range_type("F32 in (0.0, 10.5]", F32, (0.0, False), (10.5, True))},
            {"name": "aliased", "type": identifier("Rv.Percent")},
        ]},
        {"name": "Rv.comp.SET_VECTORS", "opcode": 701, "commandKind": "async", "formalParams": [
            {"name": "before", "type": U8},
            {"name": "values", "type": identifier("Rv.Bytes")},
            {"name": "duties", "type": identifier("Rv.Duties")},
        ]},
        {"name": "Rv.comp.SET_HOLDER", "opcode": 702, "commandKind": "async", "formalParams": [
            {"name": "holder", "type": identifier("Rv.Holder")},
        ]},
    ]
    return dictionary


class TestRangeTypes(unittest.TestCase):
    """Test conversion of range type descriptors"""

    def test_names(self):
        """Range types receive names that are legal in XTCE and distinct per base type and bounds"""
        cases = [
            (percent(), "U8_ge_0_le_100"),
            (range_type("I16 in [-10, 10)", I16, (-10, True), (10, False)), "I16_ge_n10_lt_10"),
            (range_type("F32 in (--, 10.5]", F32, None, (10.5, True)), "F32_le_10p5"),
            (range_type("F32 in (-0.5, --)", F32, (-0.5, False)), "F32_gt_n0p5"),
            (range_type("F32 in (1e-07, --)", F32, (1e-07, False)), "F32_gt_1en07"),
            (range_type("U8 in (--, --)", U8), "U8_unbounded"),
        ]
        for descriptor, expected in cases:
            name = range_type_name(descriptor)
            self.assertEqual(name, expected)
            self.assertFalse(set(name) & set(" ./:[](),-+"), name)

    def test_naming_is_in_place_and_repeatable(self):
        """Naming rewrites every descriptor once, keeps the FPP name, and reports each distinct range once"""
        data = {"a": [percent(), {"type": percent()}], "b": range_type("U8 in [5, --)", U8, (5, True))}
        for _ in range(2):
            found = name_range_types(data)
            self.assertEqual([item["name"] for item in found], ["U8_ge_0_le_100", "U8_ge_5"])
            self.assertEqual(data["a"][1]["type"]["name"], "U8_ge_0_le_100")
            self.assertEqual(data["a"][1]["type"]["fppName"], "U8 in [0, 100]")

    def convert(self, descriptor, is_command=False):
        """Name and convert one range type, returning the XTCE kind and data"""
        name_range_types(descriptor)
        (kind, data), = convert_range_type(descriptor, is_command).items()
        return kind, data

    def test_integer_bounds(self):
        """Exclusive integer bounds move inward as XTCE integer ranges are inclusive"""
        kind, data = self.convert(range_type("I16 in (-10, 10)", I16, (-10, False), (10, False)))
        self.assertEqual(kind, "IntegerParameterType")
        self.assertEqual(data["ValidRange"], {"minInclusive": -9, "maxInclusive": 9})
        self.assertEqual(data["IntegerDataEncoding"]["sizeInBits"], 16)
        self.assertEqual(data["IntegerDataEncoding"]["encoding"], "twosComplement")
        self.assertTrue(data["signed"])
        self.assertEqual(data["shortDescription"], "I16 in (-10, 10)")

    def test_omitted_and_redundant_bounds(self):
        """Omitted bounds, and bounds no tighter than the base type, produce no XTCE limit"""
        _, data = self.convert(range_type("U8 in [5, --)", U8, (5, True)))
        self.assertEqual(data["ValidRange"], {"minInclusive": 5})
        _, data = self.convert(range_type("U8 in [0, 255]", U8, (0, True), (255, True)))
        self.assertNotIn("ValidRange", data)
        _, data = self.convert(range_type("U8 in (--, --)", U8))
        self.assertNotIn("ValidRange", data)

    def test_float_bounds(self):
        """Float ranges keep exclusive bounds"""
        kind, data = self.convert(range_type("F32 in (0.0, 10.5]", F32, (0.0, False), (10.5, True)))
        self.assertEqual(kind, "FloatParameterType")
        self.assertEqual(data["ValidRange"], {"minExclusive": 0.0, "maxInclusive": 10.5})
        _, data = self.convert(range_type("F32 in [1, 2)", F32, (1, True), (2, False)))
        self.assertEqual(data["ValidRange"], {"minInclusive": 1.0, "maxExclusive": 2.0})

    def test_command_ranges(self):
        """Command argument types restrict values with a ValidRangeSet"""
        _, data = self.convert(percent(), is_command=True)
        self.assertNotIn("ValidRange", data)
        self.assertEqual(data["ValidRangeSet"], [{"ValidRange": {"maxInclusive": 100}}])

    def test_malformed_ranges(self):
        """Bounds must be numbers of the base type, and the base type numeric"""
        for descriptor in (
            range_type("U8 in [0.5, 2]", U8, (0.5, True), (2, True)),
            range_type("U8 in [true, 2]", U8, (True, True), (2, True)),
            range_type("F32 in [nan, 2]", F32, (float("nan"), True), (2, True)),
            range_type("F32 in [a, 2]", F32, ("a", True), (2, True)),
            range_type("bool in [0, 1]", {"name": "bool", "kind": "bool", "size": 8}, (0, True), (1, True)),
        ):
            with self.assertRaises(ValueError):
                self.convert(descriptor)

    def test_unsigned_64_bit_range_above_signed_maximum(self):
        """A range admitting values a signed 64-bit bound cannot hold is not limited, rather than limited wrongly"""
        for descriptor in (
            range_type("U64 in [1, --)", U64, (1, True)),
            range_type("U64 in [1, 2^63]", U64, (1, True), (2 ** 63, True)),
        ):
            for is_command in (False, True):
                _, data = self.convert(descriptor, is_command=is_command)
                self.assertNotIn("ValidRange", data)
                self.assertNotIn("ValidRangeSet", data)
        _, data = self.convert(range_type("U64 in [1, 2^63)", U64, (1, True), (2 ** 63, False)))
        self.assertEqual(data["ValidRange"], {"minInclusive": 1, "maxInclusive": 2 ** 63 - 1})
        _, data = self.convert(range_type("U64 in [0, 2^64)", U64, (0, True), (2 ** 64, False)))
        self.assertNotIn("ValidRange", data)

    def test_alias_of_range(self):
        """An alias of a range type is defined in full under the alias name"""
        alias = {"kind": "alias", "qualifiedName": "Rv.Percent", "type": percent(), "underlyingType": percent()}
        name_range_types(alias)
        for is_command in (False, True):
            data = convert_type_definitions([alias], {}, "Deployment", is_command)[0]["IntegerParameterType"]
            self.assertEqual(data["name"], "Rv.Percent")
            self.assertEqual(data["IntegerDataEncoding"]["sizeInBits"], 8)
            self.assertIn("ValidRangeSet" if is_command else "ValidRange", data)


class TestVectorAnalysis(unittest.TestCase):
    """Test the expansion of vector uses"""

    @classmethod
    def setUpClass(cls):
        cls.dictionary = build_dictionary()
        cls.analysis = VectorAnalysis(cls.dictionary["typeDefinitions"])

    def test_vector_of(self):
        """Vectors are found directly and through aliases; types that only hold a vector are not vectors"""
        self.assertEqual(self.analysis.vector_of(identifier("Rv.Bytes"))["qualifiedName"], "Rv.Bytes")
        self.assertEqual(self.analysis.vector_of(identifier("Rv.BytesAlias"))["qualifiedName"], "Rv.Bytes")
        for descriptor in (identifier("Rv.Holder"), identifier("Rv.Limits"), identifier("Not.Defined"), U8):
            self.assertIsNone(self.analysis.vector_of(descriptor))

    def test_generated_name_collision_rejected(self):
        """A dictionary type named as a generated vector type is an error rather than a silent replacement"""
        definitions = self.dictionary["typeDefinitions"] + [
            {"kind": "alias", "qualifiedName": "Rv.Bytes_items", "type": U8, "underlyingType": U8}]
        with self.assertRaises(ValueError):
            VectorAnalysis(definitions).convertible_definitions("Deployment")

    def test_size_types_shared(self):
        """Vectors of one maximum size share a size type, whether or not the length type is an alias, and it is named
        apart from a range of the dictionary with the same bounds"""
        aliased = self.analysis.size_type(vector("Rv.A", U8, 4, identifier("FwSizeStoreType")))
        self.assertEqual(aliased, self.analysis.size_type(vector("Rv.B", U8, 4, U16)))
        user = range_type("U16 in [--, 4]", U16, None, (4, True))
        self.assertNotEqual(aliased["name"], range_type_name(user))

    def test_size_name_collision_rejected(self):
        """An item named as the size of a vector alongside it is an error"""
        dictionary = copy.deepcopy(self.dictionary)
        dictionary["telemetryChannels"].append({"name": "Rv.comp.Bytes_size", "type": U8, "id": 599})
        with self.assertRaisesRegex(ValueError, "Bytes_size"):
            expand_vectors(dictionary, "Deployment")
        dictionary = copy.deepcopy(self.dictionary)
        command = next(c for c in dictionary["commands"] if c["name"] == "Rv.comp.SET_VECTORS")
        command["formalParams"].append({"name": "values_size", "type": U8})
        with self.assertRaisesRegex(ValueError, "values_size"):
            expand_vectors(dictionary, "Deployment")

    def test_size_type_must_be_integer(self):
        """The length representation type must resolve to an integer"""
        for length_type in (F32, identifier("Rv.Limits"), identifier("Not.Defined")):
            with self.assertRaises(ValueError):
                self.analysis.size_type(vector("Rv.Bad", U8, 2, length_type))

    def test_self_reference_terminates(self):
        """Malformed dictionaries with types that refer to themselves do not recurse forever"""
        analysis = VectorAnalysis([
            {"kind": "alias", "qualifiedName": "A", "type": identifier("B"), "underlyingType": identifier("B")},
            {"kind": "alias", "qualifiedName": "B", "type": identifier("A"), "underlyingType": identifier("A")},
        ])
        self.assertIsNone(analysis.vector_of(identifier("A")))

    def test_no_vectors_is_identity(self):
        """Dictionaries without vectors are returned untouched"""
        with open(Path(__file__).parent / "data" / "SimpleTestDictionary.json") as file_handle:
            dictionary = json.load(file_handle)
        self.assertIs(expand_vectors(dictionary, "Deployment"), dictionary)

    def test_expansion(self):
        """Each vector use becomes a size then an array; each vector type becomes an aggregate of size and items"""
        original = copy.deepcopy(self.dictionary)
        expanded = expand_vectors(self.dictionary, "Deployment")
        self.assertEqual(self.dictionary, original, "The dictionary supplied must not be modified")

        kinds = {definition["qualifiedName"]: definition["kind"] for definition in expanded["typeDefinitions"]}
        for name in ("Rv.Bytes", "Rv.Duties", "Rv.BytesAlias", "Rv.Nested"):
            self.assertEqual(kinds[name], "struct", name)
        for name in ("Rv.Bytes", "Rv.Duties", "Rv.Nested"):
            self.assertEqual((kinds[f"{name}_size"], kinds[f"{name}_items"]), ("vectorSize", "vector"), name)
        self.assertNotIn("Rv.BytesAlias_size", kinds)
        self.assertTrue({"Rv.Limits", "Rv.Percents", "Rv.Percent", "Rv.Holder"} <= set(kinds))
        definitions = {definition["qualifiedName"]: definition for definition in expanded["typeDefinitions"]}
        self.assertEqual(list(definitions["Rv.Nested"]["members"]), ["size", "items"])
        self.assertEqual(definitions["Rv.BytesAlias"]["members"], definitions["Rv.Bytes"]["members"])
        items = definitions["Rv.Nested_items"]
        self.assertEqual(items["elementType"], identifier("Rv.Bytes"))
        self.assertEqual((items["sizeReference"], items["commandSizeReference"]),
                         ("/Deployment/fprime_vector_size", "size"))
        self.assertEqual(expanded["vectorSizeParameter"], "fprime_vector_size")

        channels = {channel["name"]: channel for channel in expanded["telemetryChannels"]}
        self.assertEqual(channels["Rv.comp.Holder"]["type"], identifier("Rv.Holder"))
        self.assertEqual(channels["Rv.comp.Bytes_size"]["vectorSizeOf"], "Rv.comp.Bytes")
        size_type = channels["Rv.comp.Bytes_size"]["type"]
        self.assertEqual((size_type["kind"], size_type["name"], size_type["baseType"]), ("range", "U16_vector_size_4", U16))
        self.assertEqual(size_type["upperBound"], {"value": 4, "inclusive": True})
        self.assertEqual(channels["Rv.comp.Duties_size"]["type"]["name"], "U8_vector_size_3")
        use = channels["Rv.comp.Bytes"]["type"]
        self.assertEqual(use["kind"], "vector")
        self.assertEqual(use["name"], "Rv.Bytes_in_Rv_comp_Bytes")
        self.assertEqual(use["sizeReference"], "/Deployment/Rv/comp/Bytes_size")
        self.assertEqual(channels["Rv.comp.Bytes"]["id"], 503)
        self.assertEqual(expanded["telemetryPacketSets"][0]["members"][0]["members"],
                         ["Rv.comp.Percent", "Rv.comp.Bytes", "Rv.comp.Holder", "Rv.comp.Duties"])

        events = {event["name"]: event for event in expanded["events"]}
        size, values = events["Rv.comp.NestedSet"]["formalParams"]
        self.assertEqual(values["type"]["elementType"], identifier("Rv.Bytes"))
        size, values = events["Rv.comp.BytesSet"]["formalParams"]
        self.assertEqual(size["name"], "values_size")
        self.assertEqual(values["type"]["sizeReference"], "/Deployment/Rv/comp/BytesSet/values_size")

        commands = {command["name"]: command for command in expanded["commands"]}
        self.assertIn("Rv.comp.SET_HOLDER", commands)
        params = commands["Rv.comp.SET_VECTORS"]["formalParams"]
        self.assertEqual([param["name"] for param in params],
                         ["before", "values_size", "values", "duties_size", "duties"])
        self.assertEqual(params[2]["type"]["sizeReference"], "values_size")
        self.assertEqual(params[2]["type"]["name"], "Rv.Bytes_in_Rv_comp_SET_VECTORS_values")


class TestRangeVectorGeneration(unittest.TestCase):
    """Test the generated XTCE for a dictionary with range and vector types end-to-end"""

    @classmethod
    def setUpClass(cls):
        """Run the CLI once on the range and vector dictionary"""
        with tempfile.TemporaryDirectory() as temp_dir:
            json_path = Path(temp_dir) / "dictionary.json"
            output_path = Path(temp_dir) / "dictionary.xml"
            with open(json_path, "w") as file_handle:
                json.dump(build_dictionary(), file_handle)
            cls.result = subprocess.run(
                [sys.executable, "-m", "fprime_xtce", str(json_path), "-o", str(output_path)],
                capture_output=True,
                text=True,
            )
            assert cls.result.returncode == 0, f"CLI failed\nStdout: {cls.result.stdout}\nStderr: {cls.result.stderr}"
            cls.valid, cls.errors = validate_xtce(output_path)
            cls.root = ET.parse(output_path).getroot()

    def find(self, tag, name):
        """Find the one element of the tag and name"""
        found = [element for element in self.root.iter(f"{XTCE_NS}{tag}") if element.get("name") == name]
        self.assertEqual(len(found), 1, f"Expected one {tag} named {name}, found {len(found)}")
        return found[0]

    def names(self, tag):
        """Names of all elements of the tag"""
        return [element.get("name") for element in self.root.iter(f"{XTCE_NS}{tag}")]

    def test_schema_valid(self):
        """The generated XML validates against the XTCE schema"""
        self.assertTrue(self.valid, f"Generated XML does not validate against XSD schema. Errors: {self.errors[:5]}")

    def test_range_parameter_types(self):
        """Telemetry range types carry a ValidRange and the encoding of the base type"""
        percent_type = self.find("IntegerParameterType", "U8_ge_0_le_100")
        self.assertEqual(percent_type.find(f"{XTCE_NS}ValidRange").attrib, {"maxInclusive": "100"})
        self.assertEqual(percent_type.find(f"{XTCE_NS}IntegerDataEncoding").get("sizeInBits"), "8")
        gain_type = self.find("FloatParameterType", "F32_gt_0p0_le_10p5")
        self.assertEqual(gain_type.find(f"{XTCE_NS}ValidRange").attrib, {"minExclusive": "0.0", "maxInclusive": "10.5"})
        self.assertEqual(self.find("Parameter", "Percent").get("parameterTypeRef"), "/TestDeployment/U8_ge_0_le_100")

    def test_range_argument_types(self):
        """Command range types carry a ValidRangeSet"""
        level_type = self.find("IntegerArgumentType", "I16_ge_n10_lt_10")
        valid_range = level_type.find(f"{XTCE_NS}ValidRangeSet/{XTCE_NS}ValidRange")
        self.assertEqual(valid_range.attrib, {"minInclusive": "-10", "maxInclusive": "9"})
        command = self.find("MetaCommand", "SET_RANGES")
        refs = {arg.get("name"): arg.get("argumentTypeRef") for arg in command.iter(f"{XTCE_NS}Argument")}
        self.assertEqual(refs, {
            "percent": "/TestDeployment/U8_ge_0_le_100",
            "level": "/TestDeployment/I16_ge_n10_lt_10",
            "gain": "/TestDeployment/F32_gt_0p0_le_10p5",
            "aliased": "/TestDeployment/Rv/Percent",
        })
        self.assertIsNotNone(self.find("IntegerArgumentType", "Percent").find(f"{XTCE_NS}ValidRangeSet"))

    def test_ranges_within_types(self):
        """Arrays and structs reference the range types of their elements and members"""
        for tag in ("ArrayParameterType", "ArrayArgumentType"):
            self.assertEqual(self.find(tag, "Percents").get("arrayTypeRef"), "/TestDeployment/U8_ge_0_le_100")
        members = self.find("AggregateParameterType", "Limits").iter(f"{XTCE_NS}Member")
        self.assertEqual({member.get("name"): member.get("typeRef") for member in members}, {
            "percent": "/TestDeployment/U8_ge_0_le_100",
            "level": "/TestDeployment/I16_ge_n10_lt_10",
        })

    def test_vector_channel(self):
        """A vector channel is a size parameter followed by an array sized by it, in one container"""
        self.assertEqual(self.find("Parameter", "Bytes_size").get("parameterTypeRef"), "/TestDeployment/U16_vector_size_4")
        self.assertEqual(self.find("Parameter", "Duties_size").get("parameterTypeRef"), "/TestDeployment/U8_vector_size_3")
        self.assertEqual(self.find("Parameter", "Bytes").get("parameterTypeRef"),
                         "/TestDeployment/Rv/Bytes_in_Rv_comp_Bytes")
        array_type = self.find("ArrayParameterType", "Bytes_in_Rv_comp_Bytes")
        self.assertEqual(array_type.get("arrayTypeRef"), "/TestDeployment/U8")
        dimension = array_type.find(f"{XTCE_NS}DimensionList/{XTCE_NS}Dimension")
        self.assertEqual(dimension.find(f"{XTCE_NS}StartingIndex/{XTCE_NS}FixedValue").text, "0")
        dynamic = dimension.find(f"{XTCE_NS}EndingIndex/{XTCE_NS}DynamicValue")
        self.assertEqual(dynamic.find(f"{XTCE_NS}ParameterInstanceRef").get("parameterRef"),
                         "/TestDeployment/Rv/comp/Bytes_size")
        self.assertEqual(dynamic.find(f"{XTCE_NS}LinearAdjustment").attrib, {"slope": "1", "intercept": "-1"})
        self.assertEqual(self.find("ArrayParameterType", "Duties_in_Rv_comp_Duties").get("arrayTypeRef"),
                         "/TestDeployment/F32_ge_0p0_le_1p0")

        container = self.find("SequenceContainer", "Bytes")
        entries = [entry.get("parameterRef") for entry in container.iter(f"{XTCE_NS}ParameterRefEntry")]
        self.assertEqual(entries, ["Rv/comp/Bytes_size", "Rv/comp/Bytes"])
        self.assertEqual(container.find(f".//{XTCE_NS}Comparison").get("value"), "503")
        self.assertNotIn("Bytes_size", self.names("SequenceContainer"))

    def test_event_vectors_have_no_types(self):
        """Events are not emitted as parameters, so no array is generated that would need the size of one"""
        self.assertFalse([name for name in self.names("ArrayParameterType") if "BytesSet" in name])
        for element in self.root.iter(f"{XTCE_NS}ParameterInstanceRef"):
            if element.get("parameterRef") != "_yamcs_ignore":
                self.assertIn(element.get("parameterRef").split("/")[-1], self.names("Parameter"))

    def test_vector_packet(self):
        """Packets place each size ahead of its vector and keep every channel, so that offsets are preserved"""
        container = self.find("SequenceContainer", "Packet")
        entries = [entry.get("parameterRef") for entry in container.iter(f"{XTCE_NS}ParameterRefEntry")]
        self.assertEqual(entries, ["Rv/comp/Percent", "Rv/comp/Bytes_size", "Rv/comp/Bytes", "Rv/comp/Holder",
                                   "Rv/comp/Duties_size", "Rv/comp/Duties"])

    def test_vector_command(self):
        """A vector argument is a size argument followed by an array sized by it"""
        command = self.find("MetaCommand", "SET_VECTORS")
        refs = [(arg.get("name"), arg.get("argumentTypeRef")) for arg in command.iter(f"{XTCE_NS}Argument")]
        self.assertEqual(refs, [
            ("before", "/TestDeployment/U8"),
            ("values_size", "/TestDeployment/U16_vector_size_4"),
            ("values", "/TestDeployment/Rv/Bytes_in_Rv_comp_SET_VECTORS_values"),
            ("duties_size", "/TestDeployment/U8_vector_size_3"),
            ("duties", "/TestDeployment/Rv/Duties_in_Rv_comp_SET_VECTORS_duties"),
        ])
        entries = [entry.get("argumentRef") for entry in command.iter(f"{XTCE_NS}ArgumentRefEntry")]
        self.assertEqual(entries, ["before", "values_size", "values", "duties_size", "duties"])
        size_range = self.find("IntegerArgumentType", "U16_vector_size_4").find(f"{XTCE_NS}ValidRangeSet/{XTCE_NS}ValidRange")
        self.assertEqual(size_range.attrib, {"maxInclusive": "4"})
        array_type = self.find("ArrayArgumentType", "Bytes_in_Rv_comp_SET_VECTORS_values")
        dynamic = array_type.find(f".//{XTCE_NS}EndingIndex/{XTCE_NS}DynamicValue")
        self.assertEqual(dynamic.find(f"{XTCE_NS}ArgumentInstanceRef").get("argumentRef"), "values_size")
        self.assertEqual(dynamic.find(f"{XTCE_NS}LinearAdjustment").attrib, {"slope": "1", "intercept": "-1"})

    def test_nested_vector_types(self):
        """A vector held by another type is an aggregate of its size and an array sized by it"""
        self.assertEqual(self.result.stderr, "")
        for tag in ("AggregateParameterType", "AggregateArgumentType"):
            for name in ("Bytes", "BytesAlias", "Nested"):
                members = self.find(tag, name).iter(f"{XTCE_NS}Member")
                self.assertEqual([member.get("name") for member in members], ["size", "items"], name)
            holder = {member.get("name"): member.get("typeRef") for member in self.find(tag, "Holder").iter(f"{XTCE_NS}Member")}
            self.assertEqual(holder["bytes"], "/TestDeployment/Rv/Bytes")
        self.assertEqual(self.find("ArrayParameterType", "Nested_items").get("arrayTypeRef"), "/TestDeployment/Rv/Bytes")
        self.assertIn("Holder", self.names("Parameter"))
        self.assertIn("SET_HOLDER", self.names("MetaCommand"))

    def test_nested_vector_telemetry_size(self):
        """Telemetry: the size is decoded by the fprime-yamcs plugin, and sizes the array through its parameter"""
        size_type = self.find("StringParameterType", "Bytes_size")
        encoding = size_type.find(f"{XTCE_NS}BinaryDataEncoding")
        self.assertEqual(encoding.find(f"{XTCE_NS}SizeInBits/{XTCE_NS}FixedValue").text, "16")
        algorithm = encoding.find(f"{XTCE_NS}FromBinaryTransformAlgorithm/{XTCE_NS}AlgorithmText")
        self.assertEqual(algorithm.get("language"), "java")
        self.assertEqual(algorithm.text, "org.yamcs.mdb.FprimeVectorSizeDecoder"
                                         "({parameter: /TestDeployment/fprime_vector_size, max: 4})")
        self.assertEqual(self.find("StringParameterType", "Duties_size").find(
            f"{XTCE_NS}BinaryDataEncoding/{XTCE_NS}SizeInBits/{XTCE_NS}FixedValue").text, "8")
        reference = self.find("ArrayParameterType", "Bytes_items").find(f".//{XTCE_NS}ParameterInstanceRef")
        self.assertEqual(reference.get("parameterRef"), "/TestDeployment/fprime_vector_size")
        self.assertEqual(self.find("Parameter", "fprime_vector_size").get("parameterTypeRef"), "/TestDeployment/I64")

    def test_nested_vector_command_size(self):
        """Commands: the size is a plain limited integer member, which the array refers to by name"""
        size_type = self.find("IntegerArgumentType", "Bytes_size")
        self.assertEqual(size_type.find(f"{XTCE_NS}IntegerDataEncoding").get("sizeInBits"), "16")
        self.assertEqual(size_type.find(f"{XTCE_NS}ValidRangeSet/{XTCE_NS}ValidRange").attrib, {"maxInclusive": "4"})
        reference = self.find("ArrayArgumentType", "Bytes_items").find(f".//{XTCE_NS}ArgumentInstanceRef")
        self.assertEqual(reference.get("argumentRef"), "size")

    def test_references_resolve(self):
        """Every type reference names a type that was generated"""
        def paths(tags):
            """Absolute paths of the named elements beneath each SpaceSystem"""
            found = set()

            def visit(system, prefix):
                path = f"{prefix}/{system.get('name')}"
                for meta in system:
                    if meta.tag in (f"{XTCE_NS}TelemetryMetaData", f"{XTCE_NS}CommandMetaData"):
                        for element in meta.iter():
                            if element.tag.replace(XTCE_NS, "") in tags:
                                found.add(f"{path}/{element.get('name')}")
                for child in system.findall(f"{XTCE_NS}SpaceSystem"):
                    visit(child, path)
            visit(self.root, "")
            return found

        parameter_types = paths({"IntegerParameterType", "FloatParameterType", "ArrayParameterType",
                                 "AggregateParameterType", "EnumeratedParameterType", "StringParameterType"})
        argument_types = paths({"IntegerArgumentType", "FloatArgumentType", "ArrayArgumentType",
                                "AggregateArgumentType", "EnumeratedArgumentType", "StringArgumentType"})
        for element in self.root.iter():
            for attribute, known in (("parameterTypeRef", parameter_types), ("argumentTypeRef", argument_types)):
                reference = element.get(attribute)
                if reference is not None and ("/Rv/" in reference or "_ge_" in reference or "_gt_" in reference):
                    self.assertIn(reference, known)
        for tag, known in (("ArrayParameterType", parameter_types), ("ArrayArgumentType", argument_types)):
            for element in self.root.iter(f"{XTCE_NS}{tag}"):
                self.assertIn(element.get("arrayTypeRef"), known)


if __name__ == "__main__":
    unittest.main()

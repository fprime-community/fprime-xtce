"""Convert F Prime type definitions to XTCE ParameterType equivalents

These functions provide for type conversions from F Prime dictionary constructs into the XTCE equivalents.

Copyright (c) 2026 LeStarch. All rights reserved.

This software is Licensed under the Apache 2.0 License. See LICENSE for details.
"""

import sys
from collections.abc import Iterable, Mapping
from .utilities import convert_to_xtce_reference
from .vectors import SIZE_DECODER

# Serialized width of a string's length prefix when the dictionary does not define FwSizeStoreType
DEFAULT_STRING_SIZE_TAG_BITS = 16


def string_size_tag_bits(fprime_type_definitions):
    """ Determine the width in bits of the length prefix F Prime serializes ahead of each string.

    F Prime serializes string lengths as FwSizeStoreType, which projects may configure. The dictionary exposes this as
    an alias type definition whose underlying integer type gives the width. When the dictionary does not define it, the
    historical default of 16 bits is used.

    Args:
        fprime_type_definitions: List of F Prime type definitions from the dictionary "typeDefinitions" section

    Returns:
        width of the string length prefix in bits
    """
    for type_definition in fprime_type_definitions:
        if type_definition.get("kind") == "alias" and type_definition.get("qualifiedName") == "FwSizeStoreType":
            underlying_type = type_definition["underlyingType"]
            if underlying_type.get("kind") != "integer":
                raise ValueError(f"FwSizeStoreType must alias an integer type, found: {underlying_type.get('kind')}")
            return underlying_type["size"]
    return DEFAULT_STRING_SIZE_TAG_BITS


def convert_type_definitions(fprime_type_def_or_defs, detected_string_types, deployment, is_command=False,
                             size_tag_bits=DEFAULT_STRING_SIZE_TAG_BITS):
    """ Convert an F Prime type definition or list of type definitions to XTCE ParameterType equivalents.

    This dispatcher iterates over F Prime type definitions and routes each to the appropriate converter based on the
    "kind" field.

    Args:
        fprime_type_def_or_defs: F Prime type definition dictionary or list of dictionaries with "kind"
        detected_string_types: Dictionary to track detected string types
        deployment: Root SpaceSystem name for fully qualified type references
        is_command: True if converting for commands (uses Variable string encoding), False for telemetry (uses Fixed box)
        size_tag_bits: width in bits of the string length prefix (see string_size_tag_bits)

    Returns:
        list of XTCE ParameterType dictionaries
    """
    # Recurse for each entry if this is a list of type definitions
    assert isinstance(fprime_type_def_or_defs, (Iterable)) and not isinstance(fprime_type_def_or_defs, (bytes, str)), \
        "Expected a list of type definitions or a single type definition"
    if isinstance(fprime_type_def_or_defs, Iterable) and not isinstance(fprime_type_def_or_defs, Mapping):
        type_definitions = [convert_type_definitions(item, detected_string_types, deployment, is_command, size_tag_bits)
                            for item in fprime_type_def_or_defs]
        # Sort detected string types by name for deterministic output
        sorted_string_types = sorted(detected_string_types.items(), key=lambda x: x[0])
        return [convert_type_definitions(string, None, deployment, is_command, size_tag_bits)
                for _, string in sorted_string_types] + type_definitions
    # Otherwise convert one entry based on its kind
    kind = fprime_type_def_or_defs.get("kind")
    if kind == "enum":
        return convert_enum_definition(fprime_type_def_or_defs, deployment)
    elif kind == "array":
        return convert_array_definition(fprime_type_def_or_defs, detected_string_types, deployment)
    elif kind == "struct":
        return convert_struct_definition(fprime_type_def_or_defs, detected_string_types, deployment)
    elif kind == "alias":
        return convert_alias_definition(fprime_type_def_or_defs, deployment, is_command)
    elif kind == "integer":
        return _convert_integer_type(fprime_type_def_or_defs, deployment)
    elif kind == "float":
        return _convert_float_type(fprime_type_def_or_defs, deployment)
    elif kind == "bool":
        return _convert_boolean_type(fprime_type_def_or_defs, deployment)
    elif kind == "string":
        return _convert_string_type(fprime_type_def_or_defs, detected_string_types, deployment, is_command, size_tag_bits)
    elif kind == "range":
        return convert_range_type(fprime_type_def_or_defs, is_command)
    elif kind == "vector":
        return convert_vector_use(fprime_type_def_or_defs, detected_string_types, deployment, is_command)
    elif kind == "vectorSize":
        return convert_vector_size(fprime_type_def_or_defs, is_command)
    elif kind == "qualifiedIdentifier":
        # References to other types (enums, arrays, structs)
        # These need to be resolved in the type definitions section
        return _convert_qualified_identifier_type(fprime_type_def_or_defs, deployment)
    raise ValueError(f"Unknown type kind: {kind}")            


def _convert_integer_type(fprime_type_desc, deployment):
    """
    Convert F Prime integer type to XTCE IntegerParameterType.

    Maps:
    - U8, U16, U32, U64 (unsigned) to IntegerParameterType with unsigned encoding
    - I8, I16, I32, I64 (signed) to IntegerParameterType with signed encoding
    """
    # Type definitions use qualified names with dots (will be converted to hierarchy later)
    name = fprime_type_desc["name"]
    size_in_bits = fprime_type_desc["size"]
    signed = fprime_type_desc.get("signed", False)
    
    xtce_type = {
        "IntegerParameterType": {
            "name": name,
            "signed": signed,
            "sizeInBits": size_in_bits,
            "IntegerDataEncoding": {
                "sizeInBits": size_in_bits,
                "encoding": "twosComplement" if signed else "unsigned",
                "byteOrder": "mostSignificantByteFirst"
            }
        }
    }
    
    return xtce_type


def _convert_float_type(fprime_type_desc, deployment):
    """
    Convert F Prime float type to FloatParameterType.

    Maps:
    - F32 (32-bit float) to FloatParameterType with IEEE754 encoding
    - F64 (64-bit float) to FloatParameterType with IEEE754 encoding
    """
    name = fprime_type_desc["name"]
    size_in_bits = fprime_type_desc["size"]
    
    xtce_type = {
        "FloatParameterType": {
            "name": name,
            "sizeInBits": size_in_bits,
            "FloatDataEncoding": {
                "sizeInBits": size_in_bits,
                "encoding": "IEEE754_1985",
                "byteOrder": "mostSignificantByteFirst"
            }
        }
    }
    
    return xtce_type


# Limits of the XTCE "long" used for integer valid ranges
XTCE_LONG_MIN = -(2 ** 63)
XTCE_LONG_MAX = 2 ** 63 - 1


def _integer_valid_range(range_type):
    """ XTCE integer valid range attributes of an F Prime range type

    XTCE integer ranges are inclusive, so exclusive bounds move one toward the inside of the range. Bounds that are no
    tighter than the base type, or that an XTCE long cannot hold, are left to the encoding of the base type.

    A processor holds each bound as a signed 64-bit value, and assumes the largest such value when there is no upper
    bound. A range admitting larger values thus cannot be expressed: any valid range would reject those values. Such a
    range is not limited at all, with a warning.
    """
    base_type = range_type["baseType"]
    signed = base_type.get("signed", False)
    type_min = -(2 ** (base_type["size"] - 1)) if signed else 0
    type_max = 2 ** (base_type["size"] - (1 if signed else 0)) - 1
    valid_range = {}
    for key, attribute, step, is_tighter in (
        ("lowerBound", "minInclusive", 1, lambda value: value > type_min),
        ("upperBound", "maxInclusive", -1, lambda value: value < type_max),
    ):
        bound = range_type.get(key)
        if bound is None:
            continue
        value = bound["value"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"Range {range_type.get('fppName', range_type['name'])} has non-integer bound: {value}")
        value = value if bound["inclusive"] else value + step
        if is_tighter(value) and XTCE_LONG_MIN <= value <= XTCE_LONG_MAX:
            valid_range[attribute] = value
    if valid_range and type_max > XTCE_LONG_MAX and "maxInclusive" not in valid_range:
        print(f"[WARNING] range {range_type.get('fppName', range_type['name'])} admits values above {XTCE_LONG_MAX}, "
              "which XTCE valid ranges cannot hold: its limits are not converted", file=sys.stderr)
        return {}
    return valid_range


def _float_valid_range(range_type):
    """ XTCE float valid range attributes of an F Prime range type """
    valid_range = {}
    for key, inclusive, exclusive in (
        ("lowerBound", "minInclusive", "minExclusive"), ("upperBound", "maxInclusive", "maxExclusive")
    ):
        bound = range_type.get(key)
        if bound is None:
            continue
        value = bound["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            raise ValueError(f"Range {range_type.get('fppName', range_type['name'])} has non-numeric bound: {value}")
        valid_range[inclusive if bound["inclusive"] else exclusive] = float(value)
    return valid_range


def convert_range_type(fprime_range_type, is_command=False, name=None):
    """
    Convert F Prime range type to the XTCE type of its base type with a valid range.

    The type is encoded exactly as its base type. Telemetry types carry a ValidRange. Command argument types carry a
    ValidRangeSet, which restricts the values that may be sent.

    Args:
        fprime_range_type: F Prime range type descriptor, named for XTCE (see utilities.name_range_types):
            - kind: "range"
            - baseType: integer or float type descriptor
            - lowerBound, upperBound: optional bounds, each with "value" and "inclusive"
        is_command: True if converting for commands, False for telemetry
        name: name of the XTCE type, when it is not that of the range type (e.g. an alias of a range type)

    Returns:
        dict: XTCE IntegerParameterType or FloatParameterType structure
    """
    base_type = fprime_range_type["baseType"]
    if base_type.get("kind") == "integer":
        xtce_type = _convert_integer_type(base_type, None)
        valid_range = _integer_valid_range(fprime_range_type)
    elif base_type.get("kind") == "float":
        xtce_type = _convert_float_type(base_type, None)
        valid_range = _float_valid_range(fprime_range_type)
    else:
        raise ValueError(f"Range types must have an integer or float base type, found: {base_type.get('kind')}")
    data = list(xtce_type.values())[0]
    data["name"] = name if name is not None else fprime_range_type["name"]
    data["shortDescription"] = fprime_range_type.get("fppName", fprime_range_type["name"])
    if valid_range and is_command:
        # Named so that the telemetry to command rewrite leaves this command-only construct alone
        data["ValidRangeSet"] = [{"ValidRange": valid_range}]
    elif valid_range:
        data["ValidRange"] = valid_range
    return xtce_type


def _convert_boolean_type(fprime_type_desc, deployment):
    """
    Convert F Prime bool type to XTCE EnumeratedParameterType.

    Maps:
    - bool (8-bit boolean) to EnumeratedParameterType with values 0 (False) and 255 (True)
    """
    name = fprime_type_desc["name"]
    size_in_bits = fprime_type_desc.get("size", 8)

    xtce_type = {
        "EnumeratedParameterType": {
            "name": name,
            "IntegerDataEncoding": {
                "sizeInBits": size_in_bits,
                "encoding": "unsigned",
                "byteOrder": "mostSignificantByteFirst"
            },
            "EnumerationList": [
                {"Enumeration": {"value": "0", "label": "False"}},
                {"Enumeration": {"value": "255", "label": "True"}}
            ]
        }
    }

    return xtce_type


def _convert_string_type(fprime_type_desc, detected_string_types, deployment, is_command=False,
                         size_tag_bits=DEFAULT_STRING_SIZE_TAG_BITS):
    """
    Convert F Prime string type to XTCE StringParameterType.

    The string is serialized as a length prefix of size_tag_bits followed by the characters, so
    both the fixed telemetry size and the variable command bound include the prefix.
    """
    name = fprime_type_desc["name"]
    size_in_bytes = fprime_type_desc["size"]
    size_in_bits = size_in_bytes * 8
    string_type_name = f"{name}{size_in_bytes}"

    # Add this string type to the detected types if we have a dict to track them
    if detected_string_types is not None:
        detected_string_types[string_type_name] = fprime_type_desc

    if is_command:
        string_data_encoding = {
            "encoding": "UTF-8",
            "Variable": {
                "maxSizeInBits": size_in_bits + size_tag_bits,
                "DynamicValue": {
                    "ParameterInstanceRef": {"parameterRef": "_yamcs_ignore"}
                },
                "LeadingSize": {"sizeInBitsOfSizeTag": size_tag_bits},
            },
        }
    else:
        string_data_encoding = {
            "encoding": "UTF-8",
            "SizeInBits": {
                "Fixed": {"FixedValue": size_in_bits + size_tag_bits},
                "LeadingSize": {"sizeInBitsOfSizeTag": size_tag_bits}
            }
        }

    xtce_type = {
        "StringParameterType": {
            "name": string_type_name,
            "StringDataEncoding": string_data_encoding
        }
    }
    return xtce_type


def _convert_qualified_identifier_type(fprime_type_desc, deployment):
    """
    Convert F Prime qualified identifier (reference to enum, array, or struct).

    This creates a reference that needs to be resolved later against
    the type definitions in the F Prime dictionary.
    """
    name = fprime_type_desc["name"]

    # This is a reference type - the actual conversion depends on what it references
    xtce_type = {
        "QualifiedIdentifier": {
            "name": name,
            "typeRef": name  # Reference to be resolved
        }
    }

    return xtce_type


def convert_enum_definition(fprime_enum_def, deployment):
    """
    Convert F Prime enumeration type definition to XTCE EnumeratedParameterType.

    Args:
        fprime_enum_def: F Prime enum definition with fields:
            - kind: "enum"
            - qualifiedName: Fully qualified enum name
            - representationType: Underlying integer type
            - enumeratedConstants: List of {name, value, annotation?}
            - default: Default value
            - annotation: Description (optional)

    Returns:
        dict: XTCE EnumeratedParameterType structure
    """
    name = fprime_enum_def["qualifiedName"]
    repr_type = fprime_enum_def["representationType"]
    constants = fprime_enum_def["enumeratedConstants"]
    
    # Build enumeration list
    enum_list = []
    for const in constants:
        enum_entry = {
            "Enumeration": {
                "value": const["value"],
                "label": const["name"]
            }
        }
        if "annotation" in const:
            enum_entry["Enumeration"]["shortDescription"] = const["annotation"]
        enum_list.append(enum_entry)
    
    xtce_type = {
        "EnumeratedParameterType": {
            "name": name,
            "IntegerDataEncoding": {
                "sizeInBits": repr_type["size"],
                "encoding": "twosComplement" if repr_type.get("signed", False) else "unsigned",
                "byteOrder": "mostSignificantByteFirst"
            },
            "EnumerationList": enum_list,
        }
    }
    
    if "annotation" in fprime_enum_def:
        xtce_type["EnumeratedParameterType"]["shortDescription"] = fprime_enum_def["annotation"]

    # TODO: Add support for initialValue when XTCE processors support it
    # if "default" in fprime_enum_def:
    #     xtce_type["EnumeratedParameterType"]["initialValue"] = fprime_enum_def["default"]

    return xtce_type


def convert_array_definition(fprime_array_def, detected_string_types, deployment):
    """
    Convert F Prime array type definition to XTCE ArrayParameterType.

    Args:
        fprime_array_def: F Prime array definition with fields:
            - kind: "array"
            - qualifiedName: Fully qualified array name
            - size: Number of elements
            - elementType: Type descriptor of array elements
            - default: Default array value (optional)
            - annotation: Description (optional)
        detected_string_types: set to add strings to

    Returns:
        dict: XTCE ArrayParameterType structure
    """
    return _array_type(fprime_array_def["qualifiedName"], fprime_array_def, {"FixedValue": fprime_array_def["size"] - 1},
                       detected_string_types, deployment)


def convert_vector_size(fprime_vector_size, is_command=False):
    """
    Convert the size of a vector held by another type to an XTCE IntegerParameterType limited to the maximum size.

    The command type is the plain range type. The telemetry type is decoded by the fprime-yamcs plugin, which also
    publishes the size as the parameter the items of the vector are sized by (see vectors module documentation).
    YAMCS does not accept a custom decoder on an integer type, so the telemetry type is a string holding the size.

    Args:
        fprime_vector_size: size of a vector produced by vectors.expand_vectors, with fields:
            - kind: "vectorSize"
            - name: name of the size type
            - range: range type descriptor of the size
            - sizeParameter: reference to the parameter the decoded size is published as

    Returns:
        dict: XTCE IntegerParameterType (commands) or StringParameterType (telemetry) structure
    """
    size_range = fprime_vector_size["range"]
    if is_command:
        return convert_range_type(size_range, is_command, name=fprime_vector_size["name"])
    arguments = f"{{parameter: {fprime_vector_size['sizeParameter']}, max: {size_range['upperBound']['value']}}}"
    return {
        "StringParameterType": {
            "name": fprime_vector_size["name"],
            "shortDescription": size_range.get("fppName", size_range["name"]),
            "BinaryDataEncoding": {
                "SizeInBits": {"FixedValue": size_range["baseType"]["size"]},
                "FromBinaryTransformAlgorithm": {
                    "name": "FprimeVectorSize",
                    "AlgorithmText": {"language": "java", "#text": f"{SIZE_DECODER}({arguments})"},
                },
            },
        }
    }


def convert_vector_use(fprime_vector_use, detected_string_types, deployment, is_command=False):
    """
    Convert one use of an F Prime vector type to an XTCE ArrayParameterType sized by another parameter.

    Args:
        fprime_vector_use: use of a vector produced by vectors.expand_vectors, with fields:
            - kind: "vector"
            - name: name of the array type for this use
            - elementType: Type descriptor of vector elements
            - sizeReference: reference to the parameter or argument holding the number of elements
            - commandSizeReference: reference to use in commands, when it differs (optional)
            - annotation: Description (optional)
        detected_string_types: set to add strings to

    Returns:
        dict: XTCE ArrayParameterType structure
    """
    size_reference = fprime_vector_use["sizeReference"]
    if is_command:
        size_reference = fprime_vector_use.get("commandSizeReference", size_reference)
    ending_index = {
        "DynamicValue": {
            "ParameterInstanceRef": {"parameterRef": size_reference},
            # The last index is one less than the number of elements
            "LinearAdjustment": {"slope": 1, "intercept": -1},
        }
    }
    return _array_type(fprime_vector_use["name"], fprime_vector_use, ending_index, detected_string_types, deployment)


def _array_type(name, fprime_array_def, ending_index, detected_string_types, deployment):
    """ Build an XTCE ArrayParameterType of the given name and ending index from the elements of an F Prime type """
    element_type = fprime_array_def["elementType"]

    element_type_name = convert_to_xtce_reference(element_type["name"], deployment)

    if element_type["kind"] == "string":
        element_type_name = f"{element_type_name}{element_type['size']}"
        if detected_string_types is not None:
            detected_string_types[element_type_name] = element_type

    xtce_type = {
        "ArrayParameterType": {
            "name": name,
            "arrayTypeRef": element_type_name,
            "DimensionList": {
                # Note: XTCE supports multi-dimensional arrays, F-Prime has 1D arrays
                "Dimension": {
                    "StartingIndex": {"FixedValue": 0},
                    "EndingIndex": ending_index
                }
            }
        }
    }
    
    if "annotation" in fprime_array_def:
        xtce_type["ArrayParameterType"]["shortDescription"] = fprime_array_def["annotation"]

    # TODO: Add support for initialValue when XTCE processors support it
    # if "default" in fprime_array_def:
    #     xtce_type["ArrayParameterType"]["initialValue"] = str(fprime_array_def["default"])

    return xtce_type


def convert_struct_definition(fprime_struct_def, detected_string_types, deployment):
    """
    Convert F Prime struct type definition to XTCE AggregateParameterType.

    Args:
        fprime_struct_def: F Prime struct definition with fields:
            - kind: "struct"
            - qualifiedName: Fully qualified struct name
            - members: Dict of member names to member descriptors
                - Each member has: type, index, size?, format?, annotation?
            - default: Default struct value (optional)
            - annotation: Description (optional)
        detected_string_types: set to add strings to

    Returns:
        dict: XTCE AggregateParameterType structure
    """
    name = fprime_struct_def["qualifiedName"]
    members = fprime_struct_def["members"]

    # Build member list - sort by index to maintain order
    member_list = []
    for member_name, member_desc in members.items():
        member_type = member_desc["type"]
        member_type_name = convert_to_xtce_reference(member_type["name"], deployment)

        if member_type["kind"] == "string":
            member_type_name = f"{member_type_name}{member_type['size']}"
            detected_string_types[member_type_name] = member_type

        # Inline member arrays (e.g. `pixels: [3200] U8`) carry a "size" on the
        # member itself. XTCE members reference types by name, so synthesize a
        # named ArrayParameterType for the member and reference that instead of
        # the (scalar) element type.
        if "size" in member_desc:
            array_type_name = f"{name}_{member_name}"
            detected_string_types[array_type_name] = {
                "kind": "array",
                "qualifiedName": array_type_name,
                "size": member_desc["size"],
                "elementType": member_type,
            }
            member_type_name = convert_to_xtce_reference(array_type_name, deployment)

        member_entry = {
            "name": member_name,
            "typeRef": member_type_name
        }

        if "annotation" in member_desc:
            member_entry["shortDescription"] = member_desc["annotation"]

        # TODO: Add support for initialValue when XTCE processors support it
        # if "default" in fprime_struct_def and member_type["kind"] == "enum":
        #     member_entry["initialValue"] = fprime_struct_def["default"][member_name]
        # if "default" in fprime_struct_def and member_type["kind"] == "string":
        #     member_entry["initialValue"] = f'{{"length": {len(fprime_struct_def["default"][member_name])}, "value": "{fprime_struct_def["default"][member_name]}"}}'
        # if "default" in fprime_struct_def and isinstance(fprime_struct_def["default"][member_name], (int, bool)):
        #     member_entry["initialValue"] = fprime_struct_def["default"][member_name]

        member_list.append((member_desc["index"], member_entry))
    
    # Sort by index and extract member entries
    member_list.sort(key=lambda x: x[0])
    sorted_members = [m[1] for m in member_list]
    
    xtce_type = {
        "AggregateParameterType": {
            "name": name,
            "MemberList": [{"Member": member} for member in sorted_members]
        }
    }
    
    if "annotation" in fprime_struct_def:
        xtce_type["AggregateParameterType"]["shortDescription"] = fprime_struct_def["annotation"]

    # TODO: Add support for initialValue when XTCE processors support it
    # if "default" in fprime_struct_def:
    #     xtce_type["AggregateParameterType"]["initialValue"] = str()

    return xtce_type


def convert_alias_definition(fprime_alias_def, deployment, is_command=False):
    """
    Convert F Prime type alias definition to XTCE type reference.

    In XTCE, type aliases are typically represented by using the baseType
    attribute to derive from another type. However, for simple aliases,
    we can create a new type that references the underlying type.

    Args:
        fprime_alias_def: F Prime alias definition with fields:
            - kind: "alias"
            - qualifiedName: Fully qualified alias name
            - type: Type descriptor being aliased
            - underlyingType: The ultimate underlying type (following alias chain)
            - annotation: Description (optional)

    Returns:
        dict: XTCE type structure with baseType reference
    """
    name = fprime_alias_def["qualifiedName"]

    aliased_type = fprime_alias_def["type"]
    underlying_type = fprime_alias_def["underlyingType"]
    
    # Determine the XTCE type based on the underlying type
    underlying_kind = underlying_type["kind"]
    
    # Create a new type that extends the aliased type
    if underlying_kind == "range":
        # Defined in full, so that the valid range does not depend on how a processor inherits from base types
        xtce_type = convert_range_type(underlying_type, is_command, name=name)
    elif underlying_kind == "integer":
        xtce_type = {
            "IntegerParameterType": {
                "name": name,
                "baseType": aliased_type["name"],
                "signed": underlying_type.get("signed", False),
                "sizeInBits": underlying_type["size"]
            }
        }
    elif underlying_kind == "float":
        xtce_type = {
            "FloatParameterType": {
                "name": name,
                "baseType": aliased_type["name"],
                "sizeInBits": underlying_type["size"]
            }
        }
    elif underlying_kind == "bool":
        xtce_type = {
            "BooleanParameterType": {
                "name": name,
                "baseType": aliased_type["name"]
            }
        }
    elif underlying_kind == "string":
        xtce_type = {
            "TypeAlias": {
                "name": name,
                "baseType": "string"
            }
        }
    else:
        # For other types, create a generic reference
        xtce_type = {
            "TypeAlias": {
                "name": name,
                "baseType": aliased_type["name"]
            }
        }
    
    if "annotation" in fprime_alias_def:
        xtce_type[list(xtce_type)[0]]["shortDescription"] = fprime_alias_def["annotation"]
    
    return xtce_type
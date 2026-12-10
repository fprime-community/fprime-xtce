"""Support for F Prime vector types: a variable number of elements up to a maximum size

A vector is serialized as its size, using the length representation type of the vector, followed by that many
elements. XTCE represents this as an array whose ending index is read from another parameter (telemetry) or argument
(commands). That reference is by name, thus a vector cannot be converted once as a type definition. Instead, each
channel, event parameter and command argument of a vector type is expanded into two items:

    <name>_size: the number of elements, of the length representation type of the vector limited to its maximum size
    <name>: an array sized by <name>_size, of an array type generated for this one use

XTCE has no means for an array nested in another type to find its size. Types that hold a vector (e.g. a struct with
a vector member, an array of vectors, a vector of vectors) are not converted, nor is anything that uses them.

Copyright (c) 2026 LeStarch. All rights reserved.

This software is Licensed under the Apache 2.0 License. See LICENSE for details.
"""
import sys

from .utilities import convert_to_xtce_reference, range_type_name

SIZE_SUFFIX = "_size"


class VectorAnalysis:
    """Answers which types of a dictionary are, or hold, vectors"""

    def __init__(self, type_definitions):
        """Index the type definitions of the dictionary by qualified name"""
        self.definitions = {definition["qualifiedName"]: definition for definition in type_definitions}
        self._holds = {}

    def vector_of(self, type_descriptor):
        """Vector definition a type descriptor names, directly or through aliases, or None"""
        visited = set()
        while type_descriptor.get("kind") == "qualifiedIdentifier" and type_descriptor["name"] not in visited:
            visited.add(type_descriptor["name"])
            definition = self.definitions.get(type_descriptor["name"])
            if definition is None or definition.get("kind") == "vector":
                return definition
            if definition.get("kind") != "alias":
                return None
            type_descriptor = definition["type"]
        return None

    def holds_vector(self, type_descriptor):
        """True when the type descriptor names a vector or a type with a vector anywhere within it"""
        if type_descriptor.get("kind") != "qualifiedIdentifier":
            return False
        definition = self.definitions.get(type_descriptor["name"])
        return definition is not None and self.definition_holds_vector(definition)

    def definition_holds_vector(self, definition):
        """True when the type definition is a vector or has a vector anywhere within it"""
        name = definition["qualifiedName"]
        if name not in self._holds:
            self._holds[name] = False  # Guards against definitions that refer to themselves
            kind = definition.get("kind")
            if kind == "vector":
                held = True
            elif kind == "alias":
                held = self.holds_vector(definition["type"])
            elif kind == "array":
                held = self.holds_vector(definition["elementType"])
            elif kind == "struct":
                held = any(self.holds_vector(member["type"]) for member in definition["members"].values())
            else:
                held = False
            self._holds[name] = held
        return self._holds[name]

    def convertible_definitions(self):
        """Type definitions that convert to XTCE types: vectors convert per use, and their holders do not convert"""
        convertible = []
        for definition in self.definitions.values():
            if not self.definition_holds_vector(definition):
                convertible.append(definition)
            elif definition.get("kind") != "vector" and self.vector_of(
                    {"kind": "qualifiedIdentifier", "name": definition["qualifiedName"]}) is None:
                warn(f"type {definition['qualifiedName']} holds a vector, which XTCE cannot represent: not converted")
        return convertible

    def size_type(self, vector):
        """Type of the size of a vector: its length representation type, limited to the maximum size of the vector"""
        length_type = vector["lengthRepresentationType"]
        base_type = length_type
        if base_type.get("kind") == "qualifiedIdentifier":
            definition = self.definitions.get(base_type["name"], {})
            base_type = definition.get("underlyingType", {}) if definition.get("kind") == "alias" else {}
        if base_type.get("kind") != "integer":
            raise ValueError(f"Vector {vector['qualifiedName']} must have an integer length representation type, "
                             f"found: {length_type.get('name')}")
        size_type = {
            "kind": "range",
            "baseType": base_type,
            "upperBound": {"value": vector["maxSize"], "inclusive": True},
        }
        size_type["fppName"] = f"{length_type['name']} in [0, {vector['maxSize']}]"
        size_type["name"] = range_type_name(size_type)
        return size_type

    def expand(self, item, owner="", deployment=None, is_command=False):
        """ Expand a channel, event parameter or command argument into the items that represent it in XTCE

        Args:
            item: channel or formal parameter from the dictionary, having a "name" and a "type"
            owner: name of the event or command the formal parameter belongs to, empty for channels
            deployment: root SpaceSystem name, used to reference the size parameter in telemetry
            is_command: True for command arguments, which reference the size argument by its bare name
        Returns:
            [item] when it is not a vector, [size item, array item] when it is, None when it cannot be represented
        """
        vector = self.vector_of(item["type"])
        if vector is None:
            return None if self.holds_vector(item["type"]) else [item]
        if self.holds_vector(vector["elementType"]):
            return None
        size_name = f"{item['name']}{SIZE_SUFFIX}"
        qualified_use = f"{owner}.{item['name']}" if owner else item["name"]
        if is_command:
            size_reference = size_name
        else:
            size_reference = convert_to_xtce_reference(f"{qualified_use}{SIZE_SUFFIX}", deployment or "")
        use_type = {
            "kind": "vector",
            "name": f"{vector['qualifiedName']}_in_{qualified_use.replace('.', '_')}",
            "elementType": vector["elementType"],
            "maxSize": vector["maxSize"],
            "sizeReference": size_reference,
        }
        if "annotation" in vector:
            use_type["annotation"] = vector["annotation"]
        size_item = {
            "name": size_name,
            "type": self.size_type(vector),
            "annotation": f"Number of elements in {item['name']} (at most {vector['maxSize']})",
        }
        return [size_item, {**item, "type": use_type}]


def expand_vectors(fprime_dict, deployment):
    """ Rewrite a dictionary such that each use of a vector is a size item followed by an array item

    Type definitions that are or hold vectors are removed. Channels, event parameters and command arguments of a
    vector type are each replaced by two items (see module documentation). The size item of a channel is marked with
    "vectorSizeOf", naming the channel it sizes, as it is not a channel of its own. Channels, events and commands that
    need a type XTCE cannot represent are removed with a warning, and removed channels are taken out of packets.

    Args:
        fprime_dict: F Prime dictionary (loaded from JSON)
        deployment: root SpaceSystem name
    Returns:
        new dictionary, sharing unchanged items with the one supplied
    """
    analysis = VectorAnalysis(fprime_dict.get("typeDefinitions", []))
    if not any(definition.get("kind") == "vector" for definition in analysis.definitions.values()):
        return fprime_dict
    expanded_dict = dict(fprime_dict, typeDefinitions=analysis.convertible_definitions())

    channels, dropped = [], set()
    for channel in fprime_dict.get("telemetryChannels", []):
        expansion = analysis.expand(channel, deployment=deployment)
        if expansion is None:
            warn(f"channel {channel['name']} holds a nested vector, which XTCE cannot represent: not converted")
            dropped.add(channel["name"])
        elif len(expansion) == 1:
            channels.append(channel)
        else:
            size_item, array_item = expansion
            # The size shares the component of the channel, the name of the channel is fully qualified
            channels.extend([dict(size_item, vectorSizeOf=channel["name"]), array_item])
    expanded_dict["telemetryChannels"] = channels
    if dropped and "telemetryPacketSets" in fprime_dict:
        expanded_dict["telemetryPacketSets"] = [
            dict(packet_set, members=[
                dict(packet, members=[member for member in packet["members"] if member not in dropped])
                for packet in packet_set["members"]
            ]) for packet_set in fprime_dict["telemetryPacketSets"]
        ]

    for section, is_command in (("events", False), ("commands", True)):
        items = []
        for item in fprime_dict.get(section, []):
            expansions = [analysis.expand(param, item["name"], deployment, is_command) for param in item["formalParams"]]
            if None in expansions:
                warn(f"{section[:-1]} {item['name']} holds a nested vector, which XTCE cannot represent: not converted")
                continue
            items.append(dict(item, formalParams=[param for expansion in expansions for param in expansion]))
        expanded_dict[section] = items
    return expanded_dict


def warn(message):
    """Report something left out of the conversion"""
    print(f"[WARNING] {message}", file=sys.stderr)

"""Support for F Prime vector types: a variable number of elements up to a maximum size

A vector is serialized as its size, using the length representation type of the vector, followed by that many
elements. XTCE represents this as an array whose ending index is read from another parameter (telemetry) or argument
(commands). That reference is by name, thus a vector cannot be converted once as a type definition. Instead, each
channel, event parameter and command argument of a vector type is expanded into two items:

    <name>_size: the number of elements, of the length representation type of the vector limited to its maximum size
    <name>: an array sized by <name>_size, of an array type generated for this one use

A vector held by another type (e.g. a struct with a vector member, an array of vectors, a vector of vectors) cannot
be expanded that way, as its size is not an item of its own. Each vector type is thus also converted to an aggregate
that matches its serialization, which the types holding the vector refer to:

    <vector>: aggregate of "size" followed by "items"
    <vector>_size: type of "size"
    <vector>_items: array sized by "size"

In commands, YAMCS finds the size of an array among the members of the aggregate holding the array. In telemetry it
only looks among the parameters already extracted from the packet. The telemetry size type is therefore decoded by
org.yamcs.mdb.FprimeVectorSizeDecoder of the fprime-yamcs plugin, which publishes each size it decodes as the
parameter fprime_vector_size. The array reads the latest value of that parameter: the size that precedes it.

Copyright (c) 2026 LeStarch. All rights reserved.

This software is Licensed under the Apache 2.0 License. See LICENSE for details.
"""
from .utilities import convert_to_xtce_reference, range_type_name

SIZE_SUFFIX = "_size"
ITEMS_SUFFIX = "_items"
SIZE_MEMBER = "size"
ITEMS_MEMBER = "items"
# Parameter the size of each vector nested in a telemetry type is published as, and the decoder that publishes it
SIZE_PARAMETER = "fprime_vector_size"
SIZE_DECODER = "org.yamcs.mdb.FprimeVectorSizeDecoder"


class VectorAnalysis:
    """Finds the vector types of a dictionary and builds the types that represent them in XTCE"""

    def __init__(self, type_definitions):
        """Index the type definitions of the dictionary by qualified name"""
        self.definitions = {definition["qualifiedName"]: definition for definition in type_definitions}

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

    def nested_definitions(self, vector, deployment):
        """Type definitions that represent a vector held by another type: the aggregate, its size and its items"""
        name = vector["qualifiedName"]
        for suffix in (SIZE_SUFFIX, ITEMS_SUFFIX):
            if f"{name}{suffix}" in self.definitions:
                raise ValueError(f"Vector {name} needs the type name {name}{suffix}, which the dictionary defines")
        size = {
            "kind": "vectorSize",
            "name": f"{name}{SIZE_SUFFIX}",
            "qualifiedName": f"{name}{SIZE_SUFFIX}",
            "range": self.size_type(vector),
            "sizeParameter": convert_to_xtce_reference(SIZE_PARAMETER, deployment),
        }
        items = {
            "kind": "vector",
            "name": f"{name}{ITEMS_SUFFIX}",
            "qualifiedName": f"{name}{ITEMS_SUFFIX}",
            "elementType": vector["elementType"],
            "maxSize": vector["maxSize"],
            "sizeReference": size["sizeParameter"],
            "commandSizeReference": SIZE_MEMBER,
        }
        aggregate = {
            "kind": "struct",
            "qualifiedName": name,
            "members": {
                SIZE_MEMBER: {"type": size, "index": 0,
                              "annotation": f"Number of elements (at most {vector['maxSize']})"},
                ITEMS_MEMBER: {"type": {"kind": "qualifiedIdentifier", "name": items["name"]}, "index": 1},
            },
        }
        if "annotation" in vector:
            aggregate["annotation"] = vector["annotation"]
        return [size, items, aggregate]

    def convertible_definitions(self, deployment):
        """Type definitions that convert to XTCE types, with each vector replaced by the types that represent it"""
        convertible = []
        for definition in self.definitions.values():
            name = definition["qualifiedName"]
            aliased = self.vector_of({"kind": "qualifiedIdentifier", "name": name})
            if definition.get("kind") == "vector":
                convertible.extend(self.nested_definitions(definition, deployment))
            elif aliased is not None:
                # An alias of a vector is the same aggregate under another name
                aggregate = dict(self.nested_definitions(aliased, deployment)[-1], qualifiedName=name)
                aggregate.pop("annotation", None)
                convertible.append(dict(aggregate, **{k: definition[k] for k in ("annotation",) if k in definition}))
            else:
                convertible.append(definition)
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
        # Named apart from the ranges of the dictionary, and after the integer type such that vectors may share it
        size_type["fppName"] = f"{base_type['name']} in [0, {vector['maxSize']}]"
        size_type["name"] = f"{base_type['name']}_vector_size_{vector['maxSize']}"
        return size_type

    def expand(self, item, owner="", deployment=None, is_command=False, siblings=()):
        """ Expand a channel, event parameter or command argument into the items that represent it in XTCE

        Args:
            item: channel or formal parameter from the dictionary, having a "name" and a "type"
            owner: name of the event or command the formal parameter belongs to, empty for channels
            deployment: root SpaceSystem name, used to reference the size parameter in telemetry
            is_command: True for command arguments, which reference the size argument by its bare name
            siblings: names of the items alongside this one, which the name of the size item must not repeat
        Returns:
            [item] when it is not a vector, [size item, array item] when it is
        """
        vector = self.vector_of(item["type"])
        if vector is None:
            return [item]
        size_name = f"{item['name']}{SIZE_SUFFIX}"
        if size_name in siblings:
            raise ValueError(f"Vector {owner or item['name']} needs the name {size_name}, which the dictionary defines")
        qualified_use = f"{owner}.{item['name']}" if owner else item["name"]
        if is_command:
            size_reference = size_name
        else:
            size_reference = convert_to_xtce_reference(f"{qualified_use}{SIZE_SUFFIX}", deployment or "")
        use_name = f"{vector['qualifiedName']}_in_{qualified_use.replace('.', '_')}"
        if use_name in self.definitions:
            raise ValueError(f"Vector {qualified_use} needs the type name {use_name}, which the dictionary defines")
        use_type = {
            "kind": "vector",
            "name": use_name,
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
    """ Rewrite a dictionary such that vectors are made of types XTCE can represent

    Each vector type definition is replaced by the aggregate, size and items types that represent it within other
    types. Channels, event parameters and command arguments of a vector type are each replaced by two items (see
    module documentation). The size item of a channel is marked with "vectorSizeOf", naming the channel it sizes, as
    it is not a channel of its own. "vectorSizeParameter" names the parameter that carries the sizes of nested vectors.

    Args:
        fprime_dict: F Prime dictionary (loaded from JSON)
        deployment: root SpaceSystem name
    Returns:
        new dictionary, sharing unchanged items with the one supplied
    """
    analysis = VectorAnalysis(fprime_dict.get("typeDefinitions", []))
    if not any(definition.get("kind") == "vector" for definition in analysis.definitions.values()):
        return fprime_dict
    expanded_dict = dict(fprime_dict, typeDefinitions=analysis.convertible_definitions(deployment),
                         vectorSizeParameter=SIZE_PARAMETER)

    channels = []
    channel_names = {channel["name"] for channel in fprime_dict.get("telemetryChannels", [])}
    for channel in fprime_dict.get("telemetryChannels", []):
        expansion = analysis.expand(channel, deployment=deployment, siblings=channel_names)
        if len(expansion) == 1:
            channels.append(channel)
        else:
            size_item, array_item = expansion
            # The size shares the component of the channel, the name of the channel is fully qualified
            channels.extend([dict(size_item, vectorSizeOf=channel["name"]), array_item])
    expanded_dict["telemetryChannels"] = channels

    for section, is_command in (("events", False), ("commands", True)):
        expanded_dict[section] = [
            dict(item, formalParams=[
                expanded for param in item["formalParams"]
                for expanded in analysis.expand(param, item["name"], deployment, is_command,
                                                {sibling["name"] for sibling in item["formalParams"]})
            ]) for item in fprime_dict.get(section, [])
        ]
    return expanded_dict

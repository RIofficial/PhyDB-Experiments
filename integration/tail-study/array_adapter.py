"""Use the same PostgreSQL integer array encoding with less Python dispatch."""
from functools import lru_cache
from struct import Struct, calcsize

import psycopg
from psycopg.types.array import ListBinaryDumper, ListDumper


_INTEGER_FORMATS = {21: 'h', 23: 'i', 20: 'q'}


def _flat_integers(values):
    return 0 < len(values) <= 8192 and all(type(value) is int for value in values)


class _IntegerList:
    def _find_list_element(self, values, format):
        if _flat_integers(values):
            # Preserve psycopg's type selection for positive and negative bounds.
            return max(max(values), -min(values) - 1)
        return super()._find_list_element(values, format)


class IntegerListText(_IntegerList, ListDumper):
    def dump(self, values):
        if (self.sub_dumper is not None and self.sub_dumper.oid in _INTEGER_FORMATS
                and _flat_integers(values)):
            return ('{' + ','.join(map(str, values)) + '}').encode('ascii')
        return super().dump(values)


@lru_cache(maxsize=128)
def _array_record(element_format, count):
    return Struct('!iiiii' + ('i' + element_format) * count)


class IntegerListBinary(_IntegerList, ListBinaryDumper):
    def dump(self, values):
        element_oid = self.sub_dumper.oid if self.sub_dumper is not None else 0
        element_format = _INTEGER_FORMATS.get(element_oid)
        if element_format is None or not _flat_integers(values):
            return super().dump(values)
        width = calcsize('!' + element_format)
        parts = [width] * (2 * len(values))
        parts[1::2] = values
        return _array_record(element_format, len(values)).pack(
            1, 0, element_oid, len(values), 1, *parts
        )


def install():
    psycopg.adapters.register_dumper(list, IntegerListBinary)
    psycopg.adapters.register_dumper(list, IntegerListText)

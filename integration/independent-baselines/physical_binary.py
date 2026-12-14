"""Canonical flat-snapshot commitments with binary transport and the frozen ABI."""
from collections import OrderedDict
import ctypes as c
from hashlib import sha256
import struct
import threading
import zlib

from checkpoint_audit import require
from compare_native import Query, Span, native_functions

ZERO = bytes(32)
DOMAIN = b"PHYDB-SNAPSHOT-1"
MAX_FRAME = 4 << 20
INT64 = c.c_int64
PTR = c.POINTER(INT64)
I64 = struct.Struct("<q")
COUNTS = struct.Struct("<qqq")
BUNDLE_START = 64


def words(values):
    return struct.pack(f"<{len(values)}q", *values)


def buffer(values):
    return (INT64 * len(values))(*values)


def span(values):
    return Span(values, len(values))


def slice_span(data, offset, count):
    return Span(c.cast(c.byref(data, offset), PTR), count)


def nested(lo, hi, base_lo, base_hi):
    return all(a <= b <= d <= e for a, b, d, e in zip(base_lo, lo, hi, base_hi))


class Model:
    def __init__(self, query):
        offsets, labels, _, edges, lo, hi = query
        self.n, self.k, self.m = len(lo), len(labels), len(edges) // 4
        require(self.n and self.k and len(hi) == self.n and len(edges) % 4 == 0,
                "invalid benchmark model")
        self.digest = sha256(b"M" + words((self.n, self.k, self.m)) +
                             b"".join(map(words, (offsets, labels, edges, lo, hi)))).digest()
        self.offsets, self.labels, self.edges, self.lo, self.hi = map(
            buffer, (offsets, labels, edges, lo, hi))

    def query(self, costs, lo, hi):
        return Query(self.n, self.k, self.m, span(self.offsets), span(self.labels), costs,
                     span(self.edges), lo, hi)


class Verifier:
    def __init__(self, library):
        self.lib = native_functions(library)
        self.local = threading.local()

    def reset(self):
        self.local = threading.local()

    def cache(self, name):
        if not hasattr(self.local,name):
            setattr(self.local,name,BoundedCache(256))
        return getattr(self.local,name)

    def root(self, model, version, parent, bundle):
        h = sha256(DOMAIN + parent + model.digest + I64.pack(version))
        h.update(bundle)
        return h.digest()

    def solve_packet(self, query):
        if not hasattr(self.local, "packet"):
            self.local.packet = (INT64 * (MAX_FRAME // 8))()
        packet = self.local.packet
        used = c.c_int()
        result = self.lib.p84_solve(c.byref(query), 0, packet, len(packet), c.byref(used))
        require(result == 0 and 2 <= used.value <= len(packet), f"native solve failed ({result})")
        return used.value, packet

    def header(self, model, proof, length):
        output = (INT64 * (model.n + 1))()
        require(self.lib.p83_result_header(model.n, proof, length, output) == 0,
                "malformed validated result header")
        return tuple(output[:1] if output[0] == -1 else output)

    def solve(self, model, args):
        _, _, costs, _, _, _ = args
        query = model.query(span(buffer(costs)), span(model.lo), span(model.hi))
        used, packet = self.solve_packet(query)
        require(self.lib.p84_check(c.byref(query), Span(packet, used)) == 1,
                "query certificate rejected")
        return self.header(model, packet, used), used * 8

    def publish(self, model, index, parent, args):
        costs, rl, rh = args[2], args[6], args[7]
        require(len(costs) == model.k and len(rl) == len(rh) and len(rl) % model.n == 0
                and len(rl) // model.n <= 64, "invalid publish arguments")
        inputs = (COUNTS.pack(len(costs),len(rl),1 + len(rl)//model.n) + words(costs)
                  + words(rl) + words(rh))
        cache = self.cache("published")
        key = sha256(model.digest + inputs).digest()
        bundle = cache.get(key)
        self.local.publish_reused = bundle is not None
        if bundle is None:
            bundle = self.build_bundle(model, costs, rl, rh, inputs)
            cache.add(key,bundle)
        digest = self.root(model, index, parent, bundle)
        return digest, zlib.compress(digest + parent + bundle, 1), len(bundle) + BUNDLE_START

    def build_bundle(self, model, costs, rl, rh, inputs):
        cost_span = span(buffer(costs))
        boxes = [(model.lo, model.hi)]
        for start in range(0, len(rl), model.n):
            lo, hi = rl[start:start + model.n], rh[start:start + model.n]
            require(nested(lo, hi, model.lo, model.hi), "restriction is outside the base box")
            boxes.append((buffer(lo), buffer(hi)))
        frame = []
        for lo, hi in boxes:
            used, packet = self.solve_packet(model.query(cost_span, span(lo), span(hi)))
            length = 8 * used
            frame.extend((I64.pack(length), c.string_at(packet, length)))
        return b"".join((inputs, *frame))

    def check(self, model, version, payload, trusted, audit=None, query_index=None, reuse_read=False):
        """Authenticate every frame; reuse mathematics only inside a whole-history audit."""
        inflater = zlib.decompressobj()
        raw = bytearray(inflater.decompress(payload, MAX_FRAME + 1))
        require(inflater.eof and not inflater.unused_data
                and BUNDLE_START + COUNTS.size <= len(raw) <= MAX_FRAME, "invalid packed frame")
        view = memoryview(raw)
        root = bytes(view[:32])
        parent = bytes(view[32:64])
        bundle = view[BUNDLE_START:]
        require(root == trusted and root == self.root(model, version, parent, bundle),
                "version commitment differs from the trusted root")
        k, nr, count = COUNTS.unpack_from(bundle)
        require(k == model.k and 1 <= count <= 65 and nr == model.n * (count - 1),
                "invalid authenticated snapshot dimensions")
        require(query_index is None or 0 <= query_index < count, "unknown proof index")
        if audit is not None or reuse_read:
            key = sha256(model.digest)
            key.update(bundle)
            cache_key = key.digest()
            if audit is not None and audit.hit(cache_key):
                return parent, None

        if reuse_read:
            cache = self.cache("historical")
            remembered = cache.get(cache_key)
            self.local.read_reused = remembered is not None
            if remembered is not None:
                return parent, remembered[query_index]

        start = BUNDLE_START + COUNTS.size
        right = start + (k + nr) * 8
        cursor = right + nr * 8
        require(cursor <= len(raw), "truncated bound vectors")
        aligned = (INT64 * (len(raw) // 8)).from_buffer(raw)
        cost_span = slice_span(aligned, start, k)
        answers = {}
        for i in range(count):
            require(cursor + 8 <= len(raw), "truncated packet length")
            length, = I64.unpack_from(raw, cursor)
            cursor += 8
            require(length >= 16 and length % 8 == 0 and cursor + length <= len(raw),
                    "invalid packet length")
            if i:
                shift = (i - 1) * model.n * 8
                lower = slice_span(aligned, start + k * 8 + shift, model.n)
                upper = slice_span(aligned, right + shift, model.n)
                require(nested(lower.data[:model.n], upper.data[:model.n], model.lo, model.hi),
                        "invalid authenticated restriction")
            else:
                lower, upper = span(model.lo), span(model.hi)
            query = model.query(cost_span, lower, upper)
            proof = slice_span(aligned, cursor, length // 8)
            require(self.lib.p84_check(c.byref(query), proof) == 1, "mathematical certificate rejected")
            if reuse_read or query_index == i:
                answers[i] = self.header(model, proof.data, proof.count)
            cursor += length
        require(cursor == len(raw), "trailing bytes in authenticated frame")
        if audit is not None:
            audit.add(cache_key, count)
        if reuse_read:
            cache.add(cache_key,answers)
        return parent, answers.get(query_index)


class BoundedCache:
    def __init__(self, limit):
        self.limit = limit
        self.contexts = OrderedDict()

    def get(self, key):
        return self.contexts.get(key)

    def add(self, key, result):
        if self.limit:
            if len(self.contexts) == self.limit:
                self.contexts.popitem(last=False)
            self.contexts[key] = result


class AuditCache(BoundedCache):
    def __init__(self, limit):
        super().__init__(limit)
        self.checks = self.hits = self.packets = 0

    def hit(self, key):
        if key not in self.contexts:
            return False
        self.hits += 1
        return True

    def add(self, key, packets):
        self.checks += 1
        self.packets += packets
        super().add(key,None)

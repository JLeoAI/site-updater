"""Pure-Python reader for Unreal Engine 4.27 local-file network replays (DemoNetDriver format).

Layers, each following the engine source of the same name:
  file info + chunks        LocalFileNetworkReplayStreaming
  demo header               FNetworkDemoHeader
  demo frames               UDemoNetDriver::ReadDemoFrame (exports, external data, packets)
  packets -> bunches        UNetConnection::ReceivedPacket (InternalAck, no packet header)
  NetGUID cache             UPackageMapClient::InternalLoadObject / ReceiveNetGUIDBunch
  actor channels            UActorChannel::ProcessBunch, SerializeNewActor, ReadContentBlockHeader
  properties                FRepLayout::ReceiveProperties_BackwardsCompatible (NetFieldExport handles)
Standard library only. The game-specific mapping lives in zsreplay.py.
"""
import gzip
import struct

_f32 = struct.Struct('<f')
_u32 = struct.Struct('<I')
_i32 = struct.Struct('<i')
_u64 = struct.Struct('<Q')

# Hardcoded ENames that appear in replays (UnrealNames.inl); only the ones we need.
ENAMES = {102: 'Actor', 255: 'Control', 256: 'Voice', 215: 'Role', 216: 'RemoteRole'}


class ReplayError(Exception):
    pass


# --------------------------------------------------------------------------- byte archive
class ByteReader:
    __slots__ = ('d', 'o', 'end')

    def __init__(self, d, o=0, end=None):
        self.d = d
        self.o = o
        self.end = len(d) if end is None else end

    def at_end(self):
        return self.o >= self.end

    def u8(self):
        v = self.d[self.o]
        self.o += 1
        return v

    def u32(self):
        v = _u32.unpack_from(self.d, self.o)[0]
        self.o += 4
        return v

    def i32(self):
        v = _i32.unpack_from(self.d, self.o)[0]
        self.o += 4
        return v

    def u64(self):
        v = _u64.unpack_from(self.d, self.o)[0]
        self.o += 8
        return v

    def f32(self):
        v = _f32.unpack_from(self.d, self.o)[0]
        self.o += 4
        return v

    def raw(self, n):
        v = self.d[self.o:self.o + n]
        if len(v) != n:
            raise ReplayError('read past end at %d' % self.o)
        self.o += n
        return v

    def packed(self):
        v = 0
        s = 0
        d = self.d
        while True:
            b = d[self.o]
            self.o += 1
            v |= (b >> 1) << s
            s += 7
            if not b & 1:
                return v

    def fstring(self):
        n = self.i32()
        if n == 0:
            return ''
        if n < 0:
            s = self.raw(-2 * n).decode('utf-16-le', 'replace')
        else:
            if n > 1 << 20:
                raise ReplayError('bad string length %d at %d' % (n, self.o))
            s = self.raw(n).decode('latin-1')
        return s.rstrip('\x00')

    def fname(self):
        """UPackageMap::StaticSerializeName on a byte archive."""
        if self.u8():
            idx = self.packed()
            return ENAMES.get(idx, 'EName%d' % idx)
        s = self.fstring()
        self.i32()  # number
        return s


# --------------------------------------------------------------------------- bit archive
class Bits:
    """FBitReader: bits are read LSB first within each byte."""
    __slots__ = ('d', 'pos', 'end')

    def __init__(self, d, pos=0, end=None):
        self.d = d
        self.pos = pos
        self.end = len(d) * 8 if end is None else end

    def left(self):
        return self.end - self.pos

    def at_end(self):
        return self.pos >= self.end

    def bit(self):
        p = self.pos
        if p >= self.end:
            raise ReplayError('bit read past end')
        self.pos = p + 1
        return (self.d[p >> 3] >> (p & 7)) & 1

    def bits(self, n):
        if n == 0:
            return 0
        p = self.pos
        e = p + n
        if e > self.end:
            raise ReplayError('read %d bits past end (%d left)' % (n, self.end - p))
        self.pos = e
        d = self.d
        i = p >> 3
        if n <= 25 and i + 4 <= len(d):   # common short read: 4 indexed bytes beat a slice
            return ((d[i] | (d[i + 1] << 8) | (d[i + 2] << 16) | (d[i + 3] << 24)) >> (p & 7)) & ((1 << n) - 1)
        return (int.from_bytes(d[i:(e + 7) >> 3], 'little') >> (p & 7)) & ((1 << n) - 1)

    def raw(self, n):
        if self.pos & 7 == 0:
            p = self.pos >> 3
            if self.pos + 8 * n > self.end:
                raise ReplayError('raw read past end')
            self.pos += 8 * n
            return self.d[p:p + n]
        return self.bits(8 * n).to_bytes(n, 'little')

    def u8(self):
        return self.bits(8)

    def u16(self):
        return self.bits(16)

    def u32(self):
        return self.bits(32)

    def i32(self):
        v = self.bits(32)
        return v - (1 << 32) if v & 0x80000000 else v

    def u64(self):
        return self.bits(64)

    def f32(self):
        return _f32.unpack(self.bits(32).to_bytes(4, 'little'))[0]

    def packed(self):
        d = self.d
        p = self.pos
        end = self.end
        v = 0
        s = 0
        while True:
            if p + 8 > end:
                raise ReplayError('packed int past end')
            i = p >> 3
            sh = p & 7
            b = ((d[i] | (d[i + 1] << 8)) >> sh) & 0xFF if sh else d[i]
            p += 8
            v |= (b >> 1) << s
            if not b & 1:
                self.pos = p
                return v
            s += 7
            if s > 35:
                raise ReplayError('bad packed int')

    def serint(self, vmax):
        """FBitReader::SerializeInt(Value, ValueMax)."""
        if vmax <= 1:
            return 0
        nb = (vmax - 1).bit_length()
        # the low nb-1 bits are always present; the top bit only while it can still fit under vmax
        v = self.bits(nb - 1)
        top = 1 << (nb - 1)
        if v + top < vmax:
            p = self.pos
            if p >= self.end:
                raise ReplayError('bit read past end')
            self.pos = p + 1
            if (self.d[p >> 3] >> (p & 7)) & 1:
                v |= top
        return v

    def fstring(self):
        n = self.i32()
        if n == 0:
            return ''
        if n < 0:
            return self.raw(-2 * n).decode('utf-16-le', 'replace').rstrip('\x00')
        if n > 4096 or n * 8 > self.left():
            raise ReplayError('bad string length %d' % n)
        return self.raw(n).decode('latin-1').rstrip('\x00')

    def fname(self):
        if self.bit():
            idx = self.packed()
            return ENAMES.get(idx, 'EName%d' % idx)
        s = self.fstring()
        self.i32()
        return s

    def sub(self, n):
        """Take the next n bits as their own reader (no copy)."""
        if self.pos + n > self.end:
            raise ReplayError('sub-reader %d bits past end (%d left)' % (n, self.end - self.pos))
        r = Bits(self.d, self.pos, self.pos + n)
        self.pos += n
        return r

    def rest_int(self):
        """Remaining bits as (int, nbits) for partial-bunch merging."""
        n = self.end - self.pos
        return self.bits(n) if n else 0, n

    # ---- engine value types
    def packed_vector(self, scale, maxbits):
        """ReadPackedVector<ScaleFactor, MaxBitsPerComponent> (UE4 NetSerialization.h)."""
        nb = self.serint(maxbits)
        bias = 1 << (nb + 1)
        mx = 1 << (nb + 2)
        x = self.serint(mx)
        y = self.serint(mx)
        z = self.serint(mx)
        return ((x - bias) / scale, (y - bias) / scale, (z - bias) / scale)

    def vector(self):
        return (self.f32(), self.f32(), self.f32())

    def rotator_short(self):
        r = []
        for _ in range(3):
            r.append(self.u16() * 360.0 / 65536 if self.bit() else 0.0)
        return tuple(r)

    def rotator_byte(self):
        r = []
        for _ in range(3):
            r.append(self.u8() * 360.0 / 256 if self.bit() else 0.0)
        return tuple(r)


def bits_from_int(v, n):
    return Bits(v.to_bytes((n + 7) >> 3, 'little'), 0, n)


# --------------------------------------------------------------------------- file
CHUNK_HEADER, CHUNK_DATA, CHUNK_CHECKPOINT, CHUNK_EVENT = 0, 1, 2, 3


class ReplayFile:
    def __init__(self, path):
        opener = gzip.open if str(path).endswith('.gz') else open
        with opener(path, 'rb') as f:
            self.buf = f.read()
        r = ByteReader(self.buf)
        if r.u32() != 0x1CA2E27F:
            raise ReplayError('not a UE local replay file')
        self.file_version = r.u32()
        self.length_ms = r.u32()
        self.network_version = r.u32()
        self.changelist = r.u32()
        self.friendly_name = r.fstring().strip()
        self.is_live = r.u32()
        if self.file_version >= 3:
            self.timestamp = r.u64()
        self.compressed = r.u32() if self.file_version >= 2 else 0
        self.encrypted = 0
        if self.file_version >= 6:
            self.encrypted = r.u32()
            r.raw(r.i32())
        if self.compressed or self.encrypted:
            raise ReplayError('compressed/encrypted replays are not supported')
        self.chunks = []  # (type, offset, size)
        while r.o + 8 <= len(self.buf):
            t = r.u32()
            sz = r.i32()
            self.chunks.append((t, r.o, sz))
            r.o += sz
        self.events = []
        self.data_chunks = []
        for t, o, sz in self.chunks:
            if t == CHUNK_HEADER:
                self._header(o, sz)
            elif t == CHUNK_DATA:
                c = ByteReader(self.buf, o, o + sz)
                t1 = c.u32()
                t2 = c.u32()
                length = c.u32()
                c.i32()  # memory size
                self.data_chunks.append((t1, t2, c.o, length))
            elif t == CHUNK_EVENT:
                c = ByteReader(self.buf, o, o + sz)
                eid = c.fstring()
                grp = c.fstring()
                meta = c.fstring()
                t1 = c.u32()
                t2 = c.u32()
                n = c.i32()
                self.events.append(dict(id=eid, group=grp, meta=meta, t1=t1, t2=t2,
                                        data=self.buf[c.o:c.o + n]))

    def _header(self, o, sz):
        r = ByteReader(self.buf, o, o + sz)
        if r.u32() != 0x2CF5A13D:
            raise ReplayError('bad demo header magic')
        self.demo_version = r.u32()
        self.net_checksum = r.u32()
        self.engine_net_version = r.u32()
        self.game_net_version = r.u32()
        self.guid = r.raw(16)
        maj = struct.unpack_from('<HHH', self.buf, r.o)
        r.o += 6
        cl = r.u32()
        branch = r.fstring()
        self.engine_version = '%d.%d.%d %s cl%d' % (maj + (branch, cl))
        self.levels = []
        for _ in range(r.i32()):
            self.levels.append((r.fstring(), r.u32()))
        self.header_flags = r.u32()
        self.game_specific = [r.fstring() for _ in range(r.i32())]
        if self.engine_net_version < 17 or self.demo_version < 11:
            raise ReplayError('only UE 4.27 replays (engine net version 17) are supported')
        if not self.header_flags & 2:
            raise ReplayError('replay without level streaming fixes is not supported')


# --------------------------------------------------------------------------- export groups / guid cache
class ExportGroup:
    __slots__ = ('path', 'num', 'exports', 'name')

    def __init__(self, path, num):
        self.path = path
        self.num = num
        self.exports = {}  # handle -> name
        self.name = path.rsplit('.', 1)[-1]


class NetCache:
    def __init__(self):
        self.groups = {}       # path index -> ExportGroup
        self.by_path = {}      # path -> ExportGroup
        self.guid = {}         # netguid -> (path, outer guid)

    def path_of(self, g):
        e = self.guid.get(g)
        return e[0] if e else None

    def full_path(self, g):
        parts = []
        seen = 0
        while g and g in self.guid and seen < 16:
            p, g = self.guid[g]
            parts.append(p)
            seen += 1
        return '.'.join(reversed(parts))

    def load_object(self, r, exporting, depth=0):
        """UPackageMapClient::InternalLoadObject."""
        g = r.packed()
        if g == 0 or depth > 16:
            return g
        if g == 1 or exporting:
            flags = r.u8()
            if flags & 1:
                outer = self.load_object(r, True, depth + 1)
                path = r.fstring()
                if flags & 4:
                    r.u32()
                if exporting or g == 1:
                    self.guid[g] = (path, outer)
        return g

    def read_frame_exports(self, r):
        """UPackageMapClient::ReceiveExportData on a demo frame."""
        for _ in range(r.packed()):
            idx = r.packed()
            if r.packed():
                path = r.fstring()
                num = r.packed()
                grp = self.groups.get(idx)
                if grp is None or grp.path != path:
                    grp = ExportGroup(path, num)
                    self.groups[idx] = grp
                    self.by_path[path] = grp
            else:
                grp = self.groups[idx]
            if r.u8():
                handle = r.packed()
                r.u32()  # compatible checksum
                if r.u8():
                    name = ENAMES.get(r.packed(), '?')
                else:
                    name = r.fstring()
                    r.i32()
                grp.exports[handle] = name
        for _ in range(r.packed()):
            n = r.i32()
            b = Bits(r.raw(n))
            self.load_object(b, True)

    def receive_guid_bunch(self, b):
        """UPackageMapClient::ReceiveNetGUIDBunch."""
        if b.bit():
            raise ReplayError('rep-layout export inside a bunch (not expected in replays)')
        n = b.i32()
        if n < 0 or n > 2048:
            raise ReplayError('bad guid count %d' % n)
        for _ in range(n):
            self.load_object(b, True)


# --------------------------------------------------------------------------- frames and packets
def iter_frames(rf):
    """Yield (time_seconds, [packet bytes...]) for every demo frame, and run export data into rf.cache."""
    cache = rf.cache
    for t1, t2, off, length in rf.data_chunks:
        r = ByteReader(rf.buf, off, off + length)
        while not r.at_end():
            r.i32()  # current level index
            t = r.f32()
            cache.read_frame_exports(r)
            for _ in range(r.packed()):
                r.fstring()  # streaming level names
            r.u64()  # external data offset
            while True:  # external data
                nbits = r.packed()
                if nbits == 0:
                    break
                r.packed()
                r.raw((nbits + 7) >> 3)
            packets = []
            while True:
                r.packed()  # seen level index
                n = r.i32()
                if n == 0:
                    break
                if n < 0 or n > 1 << 20:
                    raise ReplayError('bad packet size %d at byte %d' % (n, r.o))
                packets.append(r.raw(n))
            yield t, packets


# --------------------------------------------------------------------------- connection: packets -> bunches -> channels
CLOSE_DESTROYED, CLOSE_DORMANCY, CLOSE_LEVELUNLOADED, CLOSE_RELEVANCY, CLOSE_TEAROFF = 0, 1, 2, 3, 4
MAX_PACKET_BITS = 1024 * 2 * 8   # UDemoNetConnection: MaxPacket = MAX_DEMO_READ_WRITE_BUFFER (2048)


class Bunch:
    __slots__ = ('ch', 'open', 'close', 'reason', 'reliable', 'exports', 'mapped', 'partial',
                 'pinit', 'pfinal', 'name', 'data')


class Channel:
    __slots__ = ('index', 'name', 'actor', 'archetype', 'partial', 'pheader', 'broken')

    def __init__(self, index, name):
        self.index = index
        self.name = name
        self.actor = None      # actor NetGUID once spawned
        self.archetype = None
        self.partial = None    # [int, nbits]
        self.pheader = None
        self.broken = False


class Connection:
    """Feeds packets; calls handler.on_bunch(channel, bunch, time) with complete bunches."""

    def __init__(self, cache, handler, max_packet_bits=MAX_PACKET_BITS):
        self.cache = cache
        self.handler = handler
        self.channels = {}
        self.max_bits = max_packet_bits
        self.errors = 0
        self.t = 0.0

    def packet(self, data):
        last = data[-1]
        if last == 0:
            self.errors += 1
            return
        nbits = len(data) * 8 - 1
        while not last & 0x80:
            last <<= 1
            nbits -= 1
        r = Bits(data, 0, nbits)
        cache = self.cache
        while r.left() > 0:
            b = Bunch()
            control = r.bit()
            b.open = r.bit() if control else 0
            b.close = r.bit() if control else 0
            b.reason = r.serint(15) if b.close else 0
            r.bit()  # replication paused
            b.reliable = r.bit()
            b.ch = r.packed()
            b.exports = r.bit()
            b.mapped = r.bit()
            b.partial = r.bit()
            if b.partial:
                b.pinit = r.bit()
                b.pfinal = r.bit()
            else:
                b.pinit = b.pfinal = 0
            b.name = r.fname() if (b.reliable or b.open) else None
            nb = r.serint(self.max_bits)
            b.data = r.sub(nb)
            self.raw_bunch(b)

    def raw_bunch(self, b):
        ch = self.channels.get(b.ch)
        if b.exports:
            self.cache.receive_guid_bunch(b.data)
        if ch is None:
            if not b.open and not (b.partial and not b.pinit):
                # bunch for an unknown channel (e.g. opened in a part we skipped)
                if not b.open:
                    return
            ch = Channel(b.ch, b.name or 'Actor')
            self.channels[b.ch] = ch
        if b.partial:
            if b.pinit:
                v, n = b.data.rest_int()
                ch.partial = [v, n]
                ch.pheader = b
                if not b.pfinal:
                    return
            else:
                if ch.partial is None:
                    return
                v, n = b.data.rest_int()
                ch.partial[0] |= v << ch.partial[1]
                ch.partial[1] += n
                if not b.pfinal:
                    return
            v, n = ch.partial
            h = ch.pheader
            ch.partial = None
            b.open = h.open or b.open
            b.mapped = h.mapped or b.mapped
            b.data = bits_from_int(v, n)
        try:
            self.handler.on_bunch(ch, b, self.t)
        except ReplayError:
            self.errors += 1
        if b.close:
            self.handler.on_close(ch, b.reason, self.t)
            self.channels.pop(b.ch, None)


# --------------------------------------------------------------------------- actor channels
class ActorDecoder:
    """Turns bunches into calls on a sink:
         spawn(t, ch, guid, archetype_guid, loc, rot)
         block(t, ch, obj_guid, class_guid_or_None, is_actor, has_replayout, payload_bits)
         close(t, ch, reason)
    """

    def __init__(self, cache, sink):
        self.cache = cache
        self.sink = sink
        self.errors = 0

    def on_close(self, ch, reason, t):
        if ch.actor is not None:
            self.sink.close(t, ch, reason)

    def on_bunch(self, ch, b, t):
        if ch.name != 'Actor':
            return
        r = b.data
        cache = self.cache
        if b.mapped:
            for _ in range(r.u16()):
                r.packed()
        if ch.actor is None:
            if not b.open:
                return
            self.new_actor(ch, r, t)
        sink = self.sink
        while r.left() > 0:
            has_rep = r.bit()
            if r.bit():
                obj = ch.actor
                cls = None
                is_actor = True
            else:
                is_actor = False
                obj = cache.load_object(r, False)
                if r.bit():   # stably named
                    cls = None
                else:
                    cls = cache.load_object(r, False)
                    if cls == 0:   # sub-object deleted
                        sink.deleted(t, ch, obj)
                        continue
            n = r.packed()
            sink.block(t, ch, obj, cls, is_actor, has_rep, r.sub(n))
        sink.bunch_done(t, ch, b.open)

    def new_actor(self, ch, r, t):
        """UPackageMapClient::SerializeNewActor."""
        cache = self.cache
        g = cache.load_object(r, False)
        ch.actor = g
        loc = rot = None
        arch = None
        if g and not g & 1:  # dynamic
            arch = cache.load_object(r, False)
            cache.load_object(r, False)  # level
            loc = self._qvec(r, (0.0, 0.0, 0.0))
            if r.bit():
                rot = r.rotator_short()
            self._qvec(r, (1.0, 1.0, 1.0))  # scale
            self._qvec(r, (0.0, 0.0, 0.0))  # velocity
        ch.archetype = arch
        # APlayerController::OnActorChannelOpen reads one extra byte (NetPlayerIndex)
        if 'PlayerController' in (cache.path_of(arch if arch else g) or ''):
            r.u8()
        self.sink.spawn(t, ch, g, arch, loc, rot)

    @staticmethod
    def _qvec(r, default):
        if not r.bit():
            return default
        if r.bit():
            return r.packed_vector(10, 24)
        return r.vector()


# --------------------------------------------------------------------------- property payloads
def read_props(r):
    """FRepLayout::ReceiveProperties_BackwardsCompatible_r: [(handle, Bits)] until handle 0."""
    out = []
    while True:
        h = r.packed()
        if h == 0:
            return out
        n = r.packed()
        out.append((h - 1, r.sub(n)))


def read_array(r):
    """Dynamic array in the backwards-compatible format: (array_num, [(index, [(handle, Bits)])])."""
    num = r.packed()
    els = []
    while True:
        i = r.packed()
        if i == 0:
            return num, els
        els.append((i - 1, read_props(r)))


def read_fast_array(r):
    """Custom delta (FFastArraySerializer, HISTORY_FAST_ARRAY_DELTA_STRUCT):
    returns (deleted_ids, [(replication_id, [(handle, Bits)])]) or None."""
    if not r.bit():
        return None
    r.i32()  # array replication key
    r.i32()  # base replication key
    nd = r.i32()
    nc = r.i32()
    if nd < 0 or nc < 0 or nd + nc > 100000:
        raise ReplayError('bad fast array header')
    dels = [r.i32() for _ in range(nd)]
    ch = []
    for _ in range(nc):
        rid = r.i32()
        ch.append((rid, read_props(r)))
    return dels, ch


def run(rf, sink):
    """Decode a whole replay into sink (see ActorDecoder)."""
    rf.cache = NetCache()
    dec = ActorDecoder(rf.cache, sink)
    con = Connection(rf.cache, dec)
    sink.attach(rf, rf.cache, con)
    for t, packets in iter_frames(rf):
        con.t = t
        sink.frame(t)
        for pk in packets:
            con.packet(pk)
    return con

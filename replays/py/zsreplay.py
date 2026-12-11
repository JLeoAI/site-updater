"""ZeroSpace replay -> JSON-lines event stream.

usage:  python -I zsreplay.py [--all-pos] <file.replay|file.replay.gz> <out.jsonl|out.jsonl.gz>
        python -I zsreplay.py [--all-pos] <folder> <outdir>   (every *.replay(.gz) -> outdir/<gid>.jsonl.gz)
pos is thinned to one update per unit per 1.0 s (the last position before a death or destroy is
always written); --all-pos writes every update.

Events (t = replay/game seconds):
  {"ev":"meta", ...}                                  first line: NovaSummary JSON, length, map
  {"t","ev":"spawn","id","cls","kind","player","x","y","z"}
  {"t","ev":"pos","id","x","y"}                       position, at most 1 per unit per second (see --all-pos)
  {"t","ev":"hp","id","hp"}                           Health attribute (CurrentValue) changes
  {"t","ev":"death","id","x","y"}                     Health went from >0 to 0 (the kill; heroes can die again)
  {"t","ev":"destroy","id","x","y"}                   actor removed (channel closed, reason Destroyed);
                                                      corpses linger, so this is ~5-30 s after the death
  {"t","ev":"produce"|"research","player","item","state":"queued"|"end","id"}   NovaProductionItem
                                                      life cycle ("end" = left the queue: finished or cancelled)
  {"t","ev":"research","player","item","state":"done"}           research manager completed list
  {"t","ev":"order","id","type","x","y"}              AICurrentOrderType / AIMoveToLocation
  {"t","ev":"ability","id","ability","player","x","y"[,"target"]}   ability effect at a map point
                                                      (Multicast_ParticleEffectLocation) or on one actor
                                                      ("target", Multicast_ParticleEffectTarget; x, y its spot)
  {"t","ev":"cast","id","ability","player","x","y"[,"r"]}   channelled ability fires at its aimed point
                                                      (Multicast_ChannelingFinished; r = AOERadius if sent)
Decoder layers are in ue4rep.py next to this file.
"""
import gzip
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ue4rep as u  # noqa: E402

# Stably-named sub-objects are sent by name only; map the name to its class's export group.
SUBOBJECT_CLASS = {
    'NovaOwner': 'NovaOwnerComponent',
    'NovaHero': 'NovaHeroComponent',
    'ResearchMan': 'NovaResearchManagerComponent',
    'NovaProduction': 'NovaProductionComponent',
    'NovaProductionForRallyPoint': 'NovaProductionComponent',
    'NovaResearchProduction': 'NovaResearchProduction',
    'NovaHeroSpawn': 'NovaHeroSpawnComponent',
    'NovaHeroSpawn_Harvester': 'NovaHeroSpawnComponent',
    'NovaConstructionSite': 'NovaConstructionSiteComponent',
    'Player Resources': 'NovaPlayerResourcesComponent',
}
# Dynamic actors that are not things on the map.
NOT_ON_MAP = re.compile(r'^(RTSPlayerPawn|NovaTopBarCharacter|Maguro|NovaVisionRevealActor|BP_ReplayPlayerController|'
                        r'RTSSamplePlayerController|NovaPlayerState|NovaGameState|NovaNetworkManager|NovaVisionInfo|'
                        r'RTSTeamInfo|AssignedResearchInfo|NovaProductionItem|ReplicationGraphDebugActor|'
                        r'GameplayDebugger|MutatorHandler|SupplementaryScript|Script_|NovaTowerBonus)')


def short(path):
    """'/Game/a/b/Troop_X.Troop_X_C' -> 'Troop_X_C'; 'Default__Troop_X_C' -> 'Troop_X_C'."""
    if not path:
        return None
    s = path.rsplit('.', 1)[-1]
    return s[9:] if s.startswith('Default__') else s


def r1(v):
    return round(v, 1)


class Actor:
    __slots__ = ('guid', 'cls', 'group', 'kind', 'ps', 'x', 'y', 'z', 'emitted', 'fields', 'open_t',
                 'order', 'hp', 'ctrl', 'pt', 'pend')

    def __init__(self, guid, cls, group, kind, t):
        self.guid = guid
        self.cls = cls
        self.group = group
        self.kind = kind
        self.ps = None          # owning NovaPlayerState guid
        self.ctrl = None        # Owner (controller) guid
        self.x = self.y = self.z = None
        self.emitted = False
        self.fields = {}
        self.open_t = t
        self.order = [None, None, None]
        self.hp = None
        self.pt = None          # time of the last written pos
        self.pend = False       # position changed since the last written pos


class Game:
    """Sink for ue4rep.ActorDecoder: tracks state and writes events."""

    def __init__(self, write, pos_step=1.0):
        self.w = write
        self.pos_step = pos_step  # at most one pos per unit per this many seconds (0 = every update)
        self.pending = {}     # insertion-ordered, so output order is the same every run
        self.next_flush = 0.0
        self.actors = {}      # actor guid -> Actor
        self.subs = {}        # sub-object guid -> (actor guid, group)
        self.charidx = {}     # CharacterIndices replication id -> (fast index, actor guid)
        self.fastidx = {}     # fast index -> actor guid
        self.hp_rid = {}      # Health replication id -> actor guid
        self.players = {}     # NovaPlayerState guid -> dict(name, id, ctrl)
        self.ctrl_ps = {}     # controller guid -> player state guid
        self.research_seen = {}  # ps guid -> set of AssignedResearchInfo guids
        self.stats = {'pos': 0, 'unknown_move_ids': 0, 'bad_blocks': 0}
        self._byname = {}
        self._funcs = {}
        self._ngroups = -1
        self.t = 0.0

    # ---- plumbing
    def attach(self, rf, cache, con):
        self.rf = rf
        self.cache = cache
        self.con = con

    def frame(self, t):
        self.t = t
        if self.pending and t >= self.next_flush:
            self.next_flush = t + 0.25
            step = self.pos_step
            for a in list(self.pending):
                if t - a.pt >= step:
                    self.flush(a, t)

    def ability(self, t, a, cls, loc):
        """An ability effect: at its map point, or at the caster when it sent no point."""
        x, y, z = loc
        if z < -100000 or a is None:      # zero-length vector: effect on the caster itself
            if a is None or a.x is None:
                return
            x, y = a.x, a.y
        self.w({'t': r1(t), 'ev': 'ability', 'id': a.guid if a else None, 'ability': cls,
                'player': self.player_name(self.resolve_ps(a.guid)) if a else None,
                'x': r1(x), 'y': r1(y)})
        self.stats['ability'] = self.stats.get('ability', 0) + 1

    def ability_target(self, t, a, cls, target):
        """An ability effect on one actor (Multicast_ParticleEffectTarget): written at the target's position."""
        if a is None:
            return
        tg = self.actors.get(target)
        e = {'t': r1(t), 'ev': 'ability', 'id': a.guid, 'ability': cls,
             'player': self.player_name(self.resolve_ps(a.guid)),
             'x': None if tg is None or tg.x is None else r1(tg.x),
             'y': None if tg is None or tg.y is None else r1(tg.y), 'target': target}
        self.w(e)
        self.stats['ability'] = self.stats.get('ability', 0) + 1

    def cast(self, t, a, cls, loc, use_loc, aoe):
        """A channelled ability firing (Multicast_ChannelingFinished): its aimed point, or the caster's position."""
        if a is None:
            return
        if loc is None or not use_loc:
            if a.x is None:
                return
            x, y = a.x, a.y
        else:
            x, y = loc[0], loc[1]
        e = {'t': r1(t), 'ev': 'cast', 'id': a.guid, 'ability': cls,
             'player': self.player_name(self.resolve_ps(a.guid)), 'x': r1(x), 'y': r1(y)}
        if aoe:
            e['r'] = r1(aoe)
        self.w(e)
        self.stats['cast'] = self.stats.get('cast', 0) + 1

    def flush(self, a, t):
        """Write a unit's held-back position now (it has not moved since it was held)."""
        if a.pend:
            a.pend = False
            a.pt = t
            self.pending.pop(a, None)
            self.w({'t': r1(t), 'ev': 'pos', 'id': a.guid, 'x': a.x, 'y': a.y})
            self.stats['pos'] += 1

    def finish(self):
        for a in list(self.pending):
            self.flush(a, self.t)

    def group(self, name):
        c = self.cache
        if len(c.groups) != self._ngroups:
            self._ngroups = len(c.groups)
            self._byname = {}
            self._funcs = {}
            for g in c.groups.values():
                if ':' in g.path:
                    self._funcs.setdefault(g.path.rsplit(':', 1)[1], g)
                else:
                    self._byname.setdefault(g.name, g)
        return self._byname.get(name)

    def func_group(self, name):
        self.group('')
        return self._funcs.get(name)

    def player_name(self, ps):
        p = self.players.get(ps)
        if not p:
            return None
        return p.get('name') or 'player%s' % p.get('id')

    def resolve_ps(self, guid):
        """Guid of a controller, player state or owned actor -> player state guid."""
        if guid in self.players:
            return guid
        if guid in self.ctrl_ps:
            return self.ctrl_ps[guid]
        a = self.actors.get(guid)
        if a is not None:
            return a.ps if a.ps is not None else self.ctrl_ps.get(a.ctrl)
        return None

    # ---- ActorDecoder callbacks
    def spawn(self, t, ch, guid, arch, loc, rot):
        c = self.cache
        a = self.actors.get(guid)
        if a is not None:      # re-opened (dormancy / relevancy): keep identity
            return
        path = c.path_of(arch) if arch else c.path_of(guid)
        cls = short(path)
        if arch is None and cls:   # level-placed actor: instance name -> class name
            cls = re.sub(r'(_C)?_?\d+$', '', cls) + '_C' if not cls.endswith('_C') else cls
        grp = self.group(cls) if cls else None
        gp = grp.path if grp else ''
        if '/Archetypes_Troops/' in gp and '/WorldObjects/' not in gp:
            kind = 'unit'
        elif '/Archetypes_Buildings/' in gp:
            kind = 'building'
        else:
            kind = 'other'
        a = Actor(guid, cls, grp, kind, t)
        if loc is not None:
            a.x, a.y, a.z = loc
        a.emitted = None if (arch is None or NOT_ON_MAP.match(cls or '')) else False
        self.actors[guid] = a

    def bunch_done(self, t, ch, opened):
        a = self.actors.get(ch.actor)
        if a is None:
            return
        if a.emitted is False and opened:
            if a.x is not None and (a.x or a.y or a.z) or a.ps is not None:
                a.emitted = True
                self.w({'t': r1(a.open_t), 'ev': 'spawn', 'id': a.guid, 'cls': a.cls, 'kind': a.kind,
                        'player': self.player_name(self.resolve_ps(a.guid)),
                        'x': r1(a.x or 0.0), 'y': r1(a.y or 0.0), 'z': r1(a.z or 0.0)})
            else:
                a.emitted = None
        if a.cls == 'NovaProductionItem' and a.fields.get('_new'):
            a.fields['_new'] = False
            self.production(a, 'queued')

    def close(self, t, ch, reason):
        a = self.actors.get(ch.actor)
        if a is None:
            return
        if reason != u.CLOSE_DESTROYED:
            return
        if a.emitted:
            self.flush(a, t)
            self.w({'t': r1(t), 'ev': 'destroy', 'id': a.guid,
                    'x': r1(a.x or 0.0), 'y': r1(a.y or 0.0)})
        if a.cls == 'NovaProductionItem':
            self.production(a, 'end')
        del self.actors[a.guid]

    def deleted(self, t, ch, obj):
        self.subs.pop(obj, None)

    def block(self, t, ch, obj, cls_guid, is_actor, has_rep, p):
        if is_actor:
            a = self.actors.get(ch.actor)
            if a is None:
                return
            grp = a.group
        else:
            so = self.subs.get(obj)
            if so is None:
                c = self.cache
                if cls_guid:
                    name = short(c.path_of(cls_guid))
                else:
                    name = c.path_of(obj)
                    name = SUBOBJECT_CLASS.get(name, name)
                so = [ch.actor, name, self.group(name) if name else None]
                self.subs[obj] = so
            elif so[2] is None and so[1]:
                # a class with no replicated properties has no export group, and its
                # <cls>_ClassNetCache only arrives with its first RPC: keep looking
                so[2] = self.group(so[1])
            grp = so[2]
            a = self.actors.get(so[0])
            if grp is None:
                if not so[1] or p.left() <= 0 or has_rep:
                    return
                cn = self.group(so[1] + '_ClassNetCache')
                if cn is None:
                    return
                self.rpcs(t, a, None, cn, p, so[1])
                return
        if grp is None:
            return
        try:
            if has_rep:
                p.bit()
                props = u.read_props(p)
                if props:
                    self.rep(t, a, grp, props, is_actor)
            if p.left() > 0:
                cn = self.group(grp.name + '_ClassNetCache')
                if cn is not None:
                    self.rpcs(t, a, grp, cn, p, grp.name, False)
        except u.ReplayError:
            self.stats['bad_blocks'] += 1

    def rpcs(self, t, a, grp, cn, p, cls, guard=True):
        """Fields named by a class net cache (RPCs and custom-delta properties)."""
        try:
            while p.left() > 0:
                h = p.serint(max(cn.num, 2))
                q = p.sub(p.packed())
                name = cn.exports.get(h)
                if name:
                    self.field(t, a, grp, name, q, cls)
        except u.ReplayError:
            if not guard:
                raise
            self.stats['bad_blocks'] += 1

    # ---- property handlers
    def rep(self, t, a, grp, props, is_actor):
        gname = grp.name
        ex = grp.exports
        if gname == 'NovaOwnerComponent':
            for h, q in props:
                if ex.get(h) == 'PlayerOwner':
                    a.ps = q.packed()
            return
        if gname == 'NovaPlayerState':
            ps = a.guid
            p = self.players.setdefault(ps, {})
            for h, q in props:
                n = ex.get(h)
                if n == 'PlayerNamePrivate':
                    p['name'] = q.fstring()
                elif n == 'NovaPlayerId':
                    p['id'] = q.bits(q.left())
                elif n in ('Owner', 'NovaController'):
                    g = q.packed()
                    if g:
                        p['ctrl'] = g
                        self.ctrl_ps[g] = ps
                elif n == 'bIsABot':
                    p['bot'] = q.bit()
            return
        if gname == 'NovaResearchManagerComponent':
            for h, q in props:
                if ex.get(h) == 'ManagerResearchCompletedAndAssigned':
                    self.research_done(t, a, q)
            return
        if gname == 'NovaProductionItem':
            f = a.fields
            if not f:
                f['_new'] = True
            started = f.get('bIsStarted')
            for h, q in props:
                n = ex.get(h)
                if n in ('Owner', 'ActorType', 'ResearchItem'):
                    f[n] = q.packed()
                elif n == 'bIsStarted':
                    f[n] = q.bit()
                elif n == 'TimeOrdered':
                    f[n] = q.f32()
            if f.get('bIsStarted') and not started and not f.get('_new'):
                self.production(a, 'started')
            return
        if gname == 'AssignedResearchInfo':
            for h, q in props:
                n = ex.get(h)
                if n in ('ResearchItem', 'ResearchedAtClass'):
                    a.fields[n] = q.packed()
            return
        if not is_actor or a is None:
            return
        o = a.order
        changed = False
        for h, q in props:
            n = ex.get(h)
            if n == 'AIMoveToLocation':
                o[1] = q.packed_vector(1, 20)
                changed = True
            elif n == 'AICurrentOrderType':
                o[0] = q.bits(q.left())
                changed = True
            elif n == 'Owner':
                a.ctrl = q.packed()
            elif n == 'ReplicatedLocation':
                loc = q.packed_vector(10, 24) if q.left() < 96 else q.vector()
                self.move(t, a, loc[0], loc[1], loc[2])
        if changed and a.emitted:
            v = o[1] or (None, None)
            self.w({'t': r1(t), 'ev': 'order', 'id': a.guid, 'type': o[0],
                    'x': None if v[0] is None else r1(v[0]), 'y': None if v[1] is None else r1(v[1])})

    def field(self, t, a, grp, name, q, cls=None):
        """RPC or custom-delta property named by the class net cache."""
        if name == 'Multicast_ParticleEffectLocation':
            # NovaGameplayAbility effect at a map point: one FVector_NetQuantize parameter
            q.bit()
            for h, v in u.read_props(q):
                if h == 0:
                    self.ability(t, a, cls, v.packed_vector(1, 20))
            return
        if name == 'Multicast_ParticleEffectTarget':
            # NovaGameplayAbility effect on one actor (Grapple, Merge, Cloak, Infuse Essence ...): its Target NetGUID
            q.bit()
            fg = self.func_group(name)
            for h, v in u.read_props(q):
                if (fg.exports.get(h) if fg else h) in ('Target', 0):
                    self.ability_target(t, a, cls, v.packed())
            return
        if name == 'Multicast_ChannelingFinished':
            # a channelled ability fires (Fireball, Sticky Bomb, Cleave, Plague ...): LocationTarget is a raw FVector
            q.bit()
            fg = self.func_group(name)
            loc, use_loc, use_aoe, aoe = None, 1, 0, 0.0
            for h, v in u.read_props(q):
                n = fg.exports.get(h) if fg else None
                if n == 'LocationTarget':
                    loc = v.vector() if v.left() >= 96 else v.packed_vector(1, 20)
                elif n == 'bUseTargetLocation':
                    use_loc = v.bit()
                elif n == 'bUseAOE':
                    use_aoe = v.bit()
                elif n == 'AOERadius':
                    aoe = v.f32()
            self.cast(t, a, cls, loc, use_loc, aoe if use_aoe else 0.0)
            return
        if name == 'ReplayRPCBatch_FinalVisualMove':
            q.bit()
            fg = self.func_group(name)
            for h, v in u.read_props(q):
                if fg.exports.get(h) != 'InBatchedMoves':
                    continue
                num, els = u.read_array(v)
                for _, eprops in els:
                    for _, e in eprops:
                        idx = e.u32() & 0xFFFF
                        x, y, z = e.packed_vector(10, 24)
                        g = self.fastidx.get(idx)
                        act = self.actors.get(g)
                        if act is None:
                            self.stats['unknown_move_ids'] += 1
                            continue
                        self.move(t, act, x, y, z)
            return
        if name == 'Client_FullPositionSync':
            q.bit()
            fg = self.func_group(name)
            for h, v in u.read_props(q):
                if fg.exports.get(h) == 'NewPosition' and a is not None:
                    x, y, z = v.vector() if v.left() == 96 else v.packed_vector(10, 24)
                    self.move(t, a, x, y, z)
            return
        if name == 'CharacterIndices':
            fa = u.read_fast_array(q)
            if fa is None:
                return
            dels, chg = fa
            for rid in dels:
                old = self.charidx.pop(rid, None)
                if old and self.fastidx.get(old[0]) == old[1]:
                    del self.fastidx[old[0]]
            for rid, props in chg:
                own = idx = None
                for h, v in props:
                    n = grp.exports.get(h)
                    if n == 'OwnerActor':
                        own = v.packed()
                    elif n == 'FastArrayIndex':
                        idx = v.u32()
                prev = self.charidx.get(rid, (None, None))
                own = own if own is not None else prev[1]
                idx = idx if idx is not None else prev[0]
                self.charidx[rid] = (idx, own)
                if idx is not None and own:
                    self.fastidx[idx] = own
            return
        if name == 'Health':
            fa = u.read_fast_array(q)
            if fa is None:
                return
            dels, chg = fa
            for rid in dels:
                self.hp_rid.pop(rid, None)
            for rid, props in chg:
                own = None
                hp = None
                for h, v in props:
                    n = grp.exports.get(h)
                    if n == 'OwnerActor':
                        own = v.packed()
                    elif n == 'CurrentValue':
                        hp = v.bits(v.left())
                if own is not None:
                    self.hp_rid[rid] = own
                else:
                    own = self.hp_rid.get(rid)
                act = self.actors.get(own)
                if hp is not None and act is not None and act.emitted and hp != act.hp:
                    self.w({'t': r1(t), 'ev': 'hp', 'id': own, 'hp': hp})
                    if hp == 0 and act.hp:
                        self.flush(act, t)
                        self.w({'t': r1(t), 'ev': 'death', 'id': own,
                                'x': r1(act.x or 0.0), 'y': r1(act.y or 0.0)})
                    act.hp = hp
            return

    # ---- helpers
    def move(self, t, a, x, y, z):
        x = r1(x)
        y = r1(y)
        if a.emitted and (x != a.x or y != a.y):
            if self.pos_step and a.pt is not None and t - a.pt < self.pos_step:
                if not a.pend:
                    a.pend = True
                    self.pending[a] = None
            else:
                if a.pend:
                    a.pend = False
                    self.pending.pop(a, None)
                a.pt = t
                self.w({'t': r1(t), 'ev': 'pos', 'id': a.guid, 'x': x, 'y': y})
                self.stats['pos'] += 1
        a.x, a.y, a.z = x, y, z

    def production(self, a, state):
        f = a.fields
        c = self.cache
        at = f.get('ActorType')
        ri = f.get('ResearchItem')
        ps = self.resolve_ps(f.get('Owner'))
        path = c.path_of(at) if at else (c.path_of(ri) if ri else None)
        if not path:
            return
        item = short(path)
        ev = 'research' if (item.startswith('RI_') or '/Archetypes_ResearchItems/' in path) else 'produce'
        self.w({'t': r1(self.t), 'ev': ev, 'player': self.player_name(ps), 'item': item,
                'state': state, 'id': a.guid})

    def research_done(self, t, a, q):
        if a is None:
            return
        ps = a.guid if a.guid in self.players else self.resolve_ps(a.guid)
        seen = self.research_seen.setdefault(ps, set())
        num, els = u.read_array(q)
        for _, props in els:
            for _, v in props:
                g = v.packed()
                if g in seen:
                    continue
                seen.add(g)
                info = self.actors.get(g)
                ri = info.fields.get('ResearchItem') if info else None
                item = short(self.cache.path_of(ri)) if ri else None
                if t > 1.0:   # the opening tech list is sent in the first second
                    self.w({'t': r1(t), 'ev': 'research', 'player': self.player_name(ps),
                            'item': item, 'state': 'done'})


def meta_line(rf):
    m = {'ev': 'meta', 'length': round(rf.length_ms / 1000.0, 3),
         'map': rf.levels[0][0] if rf.levels else None, 'engine': rf.engine_version}
    for kv in rf.game_specific:
        if kv.startswith('NovaGameID='):
            m['gid'] = kv.split('=', 1)[1]
    for e in rf.events:
        if e['group'] == 'NovaSummary':
            try:
                m['summary'] = json.loads(e['meta'])
            except ValueError:
                m['summary_raw'] = e['meta']
    return m


def convert(src, dst, pos_step=1.0):
    t0 = time.time()
    rf = u.ReplayFile(src)
    if dst.endswith(('.gz', '.gz.part')):
        fh = gzip.open(dst, 'wt', encoding='utf-8', newline='\n', compresslevel=6)
    else:
        fh = open(dst, 'w', encoding='utf-8', newline='\n')
    with fh as f:
        dumps = json.JSONEncoder(separators=(',', ':'), ensure_ascii=False).encode

        def write(o):
            f.write(dumps(o))
            f.write('\n')

        write(meta_line(rf))
        g = Game(write, pos_step)
        con = u.run(rf, g)
        g.finish()
    return {'file': os.path.basename(src), 'seconds': round(time.time() - t0, 2),
            'packet_errors': con.errors, **g.stats}


def main(argv):
    step = 1.0
    if '--all-pos' in argv:
        argv = [x for x in argv if x != '--all-pos']
        step = 0.0
    if len(argv) != 3:
        print(__doc__)
        return 2
    src, dst = argv[1], argv[2]
    if os.path.isdir(src):
        os.makedirs(dst, exist_ok=True)
        files = sorted(n for n in os.listdir(src) if n.endswith(('.replay', '.replay.gz')))
        bad = 0
        for i, n in enumerate(files):
            out = os.path.join(dst, re.sub(r'\.replay(\.gz)?$', '', n) + '.jsonl.gz')
            try:
                r = convert(os.path.join(src, n), out + '.part', step)
                os.replace(out + '.part', out)
                print('%d/%d %s' % (i + 1, len(files), json.dumps(r)), flush=True)
            except Exception as e:  # keep going over a folder; report the file
                bad += 1
                print('%d/%d %s FAILED %s: %s' % (i + 1, len(files), n, type(e).__name__, e), flush=True)
        return 1 if bad else 0
    r = convert(src, dst, step)
    print(json.dumps(r))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

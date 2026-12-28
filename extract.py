"""Pulls the player heads, faces, bodies and palettes out of the ROM into assets.js.
Usage: python3 extract.py "Animal Crossing - Wild World (USA) (Rev 1).nds"   (stdlib only)"""
import base64, json, math, struct, sys

u16 = lambda d, o: struct.unpack_from('<H', d, o)[0]
s16 = lambda d, o: struct.unpack_from('<h', d, o)[0]
u32 = lambda d, o: struct.unpack_from('<I', d, o)[0]
s32 = lambda d, o: struct.unpack_from('<i', d, o)[0]
s10 = lambda v: (v & 1023) - ((v & 512) << 1)


def rom_files(rom):
    fnt, fat = u32(rom, 0x40), u32(rom, 0x48)
    out = {}
    def walk(d, path):
        e = fnt + (d & 0xfff) * 8
        o, i = fnt + u32(rom, e), u16(rom, e + 4)
        while rom[o]:
            n = rom[o] & 127
            name = path + rom[o + 1:o + 1 + n].decode('shift-jis', 'replace')
            is_dir = rom[o] & 128
            o += 1 + n
            if is_dir:
                walk(u16(rom, o), name + '/')
                o += 2
            else:
                out[name] = (u32(rom, fat + i * 8), u32(rom, fat + i * 8 + 4))
                i += 1
    walk(0xf000, '')
    return out


def unlz(d):
    if d[:4] != b'LZ77':
        return d
    n, o, p = u32(d, 4) >> 8, bytearray(), 8
    while len(o) < n:
        flags = d[p]; p += 1
        for b in range(8):
            if len(o) >= n: break
            if flags & (0x80 >> b):
                c = d[p] << 8 | d[p + 1]; p += 2
                for _ in range((c >> 12) + 3): o.append(o[-(c & 0xfff) - 1])
            else:
                o.append(d[p]); p += 1
    return bytes(o[:n])


def ndict(d, o):
    n, e = d[o + 1], o + u16(d, o + 6)
    sz, names = u16(d, e), e + u16(d, e + 2)
    return [(d[names + 16 * i:names + 16 * i + 16].split(b'\0')[0].decode(), d[e + 4 + sz * i:e + 4 + sz * (i + 1)])
            for i in range(n)]


def section(d, tag):
    h = u16(d, 12)
    return next(u32(d, h + 4 * i) for i in range(u16(d, 14)) if d[u32(d, h + 4 * i):][:4] == tag)


def textures(d):
    """{name: {w, h, px, a}}, px = base64, one byte per texel: a palette index.
    a = 1: index 0 is transparent; a = 2: the top 3 bits are opacity (A3I5 format)."""
    t, out = section(d, b'TEX0'), {}
    for name, e in ndict(d, t + u16(d, t + 14)):
        p = u32(e, 0)
        fmt, w, h, o = p >> 26 & 7, 8 << (p >> 20 & 7), 8 << (p >> 23 & 7), t + u32(d, t + 20) + (p & 0xffff) * 8
        bits = {1: 8, 2: 2, 3: 4, 4: 8}[fmt]
        px = bytes(b >> s & (1 << bits) - 1 for b in d[o:o + w * h * bits // 8] for s in range(0, 8, bits))
        out[name] = dict(w=w, h=h, a=2 if fmt == 1 else p >> 29 & 1, px=base64.b64encode(px).decode())
    return out


def palettes(d):
    t, out = section(d, b'TEX0'), {}
    base = t + u32(d, t + 0x38)
    pals = [(n, base + u16(e, 0) * 8) for n, e in ndict(d, t + u32(d, t + 0x34))]
    for name, o in pals:
        end = min([x for _, x in pals if x > o] + [len(d) - 1, o + 512])
        out[name] = [[(u16(d, i) >> s & 31) * 255 // 31 for s in (0, 5, 10)] for i in range(o, end, 2)]
    return out


# Matrices are 4 rows of 3 (row-vector convention, like the DS): v' = v*M + M[3]
def mul(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(3)) + (b[3][c] if r == 3 else 0) for c in range(3)] for r in range(4)]


def node_matrix(d, o):
    f, m0 = u16(d, o), s16(d, o + 2) / 4096
    o += 4
    t, r, s = [0, 0, 0], [1, 0, 0, 0, 1, 0, 0, 0, 1], [1, 1, 1]
    if not f & 1:
        t = [s32(d, o + 4 * i) / 4096 for i in range(3)]; o += 12
    if not f & 2:
        if f & 8:
            a, b = s16(d, o) / 4096, s16(d, o + 2) / 4096; o += 4
            idx = f >> 4 & 15
            rest = iter([a, b, -b if f & 0x200 else b, -a if f & 0x400 else a])
            r = [(-1 if f & 0x100 else 1) if i == idx else 0 if i // 3 == idx // 3 or i % 3 == idx % 3 else next(rest)
                 for i in range(9)]
        else:
            r = [m0] + [s16(d, o + 2 * i) / 4096 for i in range(8)]; o += 16
    if not f & 4:
        s = [s32(d, o + 4 * i) / 4096 for i in range(3)]
    return [[r[i * 3 + c] * s[i] for c in range(3)] for i in range(3)] + [t]


NPARAM = {0x00: 0, 0x14: 1, 0x21: 1, 0x22: 1, 0x23: 2, 0x24: 1, 0x25: 1, 0x26: 1, 0x27: 1, 0x28: 1, 0x40: 1, 0x41: 0}


ARMS = {'Larm1': -0.9, 'Rarm1': 0.9}  # radians


def model(d):
    """-> ([{tex, pal, wrap, v:[x,y,z,u,v,nx,ny,nz, ...]}], {node name: world matrix})"""
    m = section(d, b'MDL0')
    b = m + u32(ndict(d, m + 8)[0][1], 0)
    sbc, mats, shps = (b + u32(d, b + o) for o in (4, 8, 12))
    nodes = [(n, node_matrix(d, b + 0x40 + u32(e, 0))) for n, e in ndict(d, b + 0x40)]
    mat = [dict(o=mats + u32(e, 0)) for _, e in ndict(d, mats + 4)]
    for key, off in (('tex', 0), ('pal', 2)):
        for n, e in ndict(d, mats + u16(d, mats + off)):
            for i in d[mats + u16(e, 0):][:e[2]]: mat[i][key] = n
    shapes = [shps + u32(e, 0) for _, e in ndict(d, shps)]
    ident = [[1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]]
    stack, world, cur, material, parts, p = {}, {}, ident, 0, [], sbc

    def draw(o, mt, cur):
        w, h = u16(d, mt['o'] + 32), u16(d, mt['o'] + 34)
        attr = u32(d, mt['o'] + 12)
        q, end = o + u32(d, o + 8), o + u32(d, o + 8) + u32(d, o + 12)
        pos, uv, nrm, prim, verts, out = [0, 0, 0], [0, 0], [0, 0, 1], 0, [], []
        while q < end:
            ops = d[q:q + 4]; q += 4
            for op in ops:
                a = [u32(d, q + 4 * i) for i in range(NPARAM[op])]; q += 4 * len(a)
                if op == 0x14: cur = stack[a[0] & 31]
                elif op == 0x21:
                    n = [s10(a[0] >> s) / 512 for s in (0, 10, 20)]
                    nrm = [sum(n[k] * cur[k][c] for k in range(3)) for c in range(3)]
                elif op == 0x22: uv = [s16(d, q - 4) / 16 / w, s16(d, q - 2) / 16 / h]
                elif op == 0x40: prim, verts = a[0] & 3, []
                elif op == 0x41:
                    n = len(verts)
                    tris = {0: [(i, i + 1, i + 2) for i in range(0, n - 2, 3)],
                            1: [t for i in range(0, n - 3, 4) for t in ((i, i + 1, i + 2), (i, i + 2, i + 3))],
                            2: [(i, i + 1, i + 2) if i % 2 == 0 else (i + 1, i, i + 2) for i in range(n - 2)],
                            3: [t for i in range(0, n - 3, 2) for t in ((i, i + 1, i + 3), (i, i + 3, i + 2))]}[prim]
                    for t in tris:
                        for i in t: out += verts[i]
                elif op:
                    v = a[0]
                    if op == 0x23: pos = [s16(d, q - 8) / 4096, s16(d, q - 6) / 4096, s16(d, q - 4) / 4096]
                    elif op == 0x24: pos = [s10(v >> s) / 64 for s in (0, 10, 20)]
                    elif op == 0x28: pos = [pos[i] + s10(v >> 10 * i) / 4096 for i in range(3)]
                    else:
                        i, j = {0x25: (0, 1), 0x26: (0, 2), 0x27: (1, 2)}[op]
                        pos = pos[:]; pos[i], pos[j] = s16(d, q - 4) / 4096, s16(d, q - 2) / 4096
                    verts.append([sum(pos[k] * cur[k][c] for k in range(3)) + cur[3][c] for c in range(3)] + uv + nrm)
        # texture wrap bits: 1 repeatS, 2 repeatT, 4 mirrorS, 8 mirrorT
        parts.append(dict(tex=mt['tex'], pal=mt['pal'], wrap=u32(d, mt['o'] + 20) >> 16 & 15,
                          two=int(attr >> 6 & 3 == 3), alpha=round((attr >> 16 & 31) / 31, 2), v=[round(x, 3) for x in out]))

    while True:
        c = d[p]; op, fl = c & 31, c >> 5; p += 1
        if op == 1: break
        elif op == 0: pass
        elif op == 2: p += 2
        elif op == 3: cur = stack[d[p]]; p += 1
        elif op == 4: material = d[p]; p += 1
        elif op == 5: draw(shapes[d[p]], mat[material], cur); p += 1
        elif op == 6:
            node = d[p]; p += 3
            store = d[p] if fl & 1 else None; p += fl & 1
            if fl & 2: cur = stack[d[p]]; p += 1
            cur = mul(nodes[node][1], cur)
            if nodes[node][0] in ARMS:  # models are stored in a T-pose; lower the arms
                s, k = math.sin(ARMS[nodes[node][0]]), math.cos(ARMS[nodes[node][0]])
                cur = [[x * k - y * s, x * s + y * k, z] for x, y, z in cur[:3]] + [cur[3]]
            world[nodes[node][0]] = cur
            if store is not None: stack[store] = cur
        elif op == 11:  # scale vertices up, or (flag) back down
            k = s32(d, b + 0x1c) / 4096
            cur = [[x * (1 / k if fl else k) for x in r] for r in cur[:3]] + [cur[3]]
        elif op == 12: p += 2  # shiny reflection mapping: not reproduced, drawn with its plain texture
        elif op in (7, 8):  # camera-facing part: left at its resting angle
            p += 1 + (fl & 1)
            if fl & 2: cur = stack[d[p]]; p += 1
        else: raise ValueError(f'unhandled render command {c:#x}')
    return parts, world


def main(path):
    rom = open(path, 'rb').read()
    assert rom[12:15] == b'ADM', 'not an Animal Crossing: Wild World ROM'
    files = rom_files(rom)
    load = lambda n: unlz(rom[slice(*files[n])])
    items = rom[slice(*files['item_info/dma.bin'])]  # 20-byte records: 2 bytes, then the name
    name = lambda o: items[o + 2:o + 20].split(b'\0')[0].decode('cp1252')
    pal = [next(iter(palettes(load(f'PPal/{k // 32}/{k}.nsbtx')).values())) for k in range(192)]

    def head(k, folder='PHead'):
        d = load(f'{folder}/{k // 32}/{k}.nsbmd')
        parts, tex = model(d)[0], textures(d)
        if tex.get('m.0', {}).get('w') == 64:  # full-face masks bring their own, wider mouth area: don't swap it
            tex['mask'] = tex['m.0']
            for p in parts: p['tex'] = 'mask' if p['tex'] == 'm.0' else p['tex']
        used = {p['tex'] for p in parts} - {'e.0', 'm.0'}
        return dict(parts=parts, tex={n: t for n, t in tex.items() if n in used},
                    pal={n: p for n, p in palettes(d).items() if n not in ('skin_pl', 'hair_pl')})
    heads = [head(k) for k in range(32)]  # 16 hairstyles, then the same 16 flattened to fit under hats
    # Models 128-135 show the player's own designs (see design_hat), 156 is unused and 60-63 repeat the white veil. Flowers are named 8 records early,
    # except the last few, which skip unused flowers.
    hats = []
    for k in [*range(32, 60), *range(64, 128), *range(136, 156), 157]:
        rec = k if k < 128 else {154: 154, 155: 157, 157: 160}.get(k, k - 8)
        hats.append(dict(head(k), name=name(18720 + 20 * (rec - 32))))
    for h in hats:  # whole = replaces the entire head; flat = needs the flattened hair
        names = {p['tex'] for p in h['parts']}
        h['whole'], h['flat'] = int('e.0' in names), int('ear' in names)
    design_hat = dict(head(129), whole=0, flat=1)
    # Glasses, masks and beards, then flowers held in the mouth. The models in between are spares.
    extras = [dict(head(k, 'PGls'), name=name(21460 + 20 * rec))
              for k, rec in [*((k, k) for k in range(38)), *((k, k + 18) for k in range(64, 72)), (73, 92)]]
    assert extras[24]['name'] == 'monocle' and extras[-1]['name'] == 'gold roses'
    d = load('menu/desi/b_myd_ten0_obj.bpl')  # the 16 palettes of the design editor; colour 0 is unused
    design_pal = [[[(u16(d, p + 2 * i) >> s & 31) * 255 // 31 for s in (0, 5, 10)] for i in range(16)] for p in range(0, 512, 32)]
    shirts = []
    for k in range(256):
        d = load(f'cloth/{k // 16}/cloth{k:03d}.nsbtx')
        shirts.append(dict(name=name(8480 + 20 * k), tex=textures(d)['cloth'], pal=palettes(d)['cloth']))
    assert shirts[1]['name'] == 'one-ball shirt' and hats[0]['name'] == "pilot's cap" and hats[-1]['name'] == 'four-leaf clover'
    faces = [[t[f'{p}.{i}'] for p, n in (('e', 8), ('m', 6)) for i in range(n)]  # 8 eyes, then 6 mouths
             for t in (textures(load(f'PFcTx/0/{k}.nsbtx')) for k in range(32))]  # 16-31: the same faces, stung by bees
    bodies = []
    for n in ('boy', 'grl'):
        d = load(f'PBody/{n}.nsbmd')
        parts, world = model(d)
        bodies.append(dict(parts=parts, tex=textures(d), pal=palettes(d), head=world['head']))
    data = dict(skin=[pal[i * 8:i * 8 + 8] for i in range(16)],       # [face][tan]
                hair=[pal[128 + i * 8:136 + i * 8] for i in range(8)],  # [colour][tan]
                heads=heads, faces=faces, bodies=bodies, hats=hats, shirts=shirts,
                extras=extras, designHat=design_hat, designPal=design_pal)
    # self-check: every part is whole triangles and finite in size
    for part in [p for x in heads + bodies + hats + extras + [design_hat] for p in x['parts']]:
        assert part['v'] and len(part['v']) % 24 == 0 and max(map(abs, part['v'])) < 64
    open('assets.js', 'w').write('const A=' + json.dumps(data, separators=(',', ':')) + ';')
    print(len(hats), 'hats,', len(shirts), 'shirts,', len(extras), 'extras; wrote assets.js')


main(sys.argv[1])

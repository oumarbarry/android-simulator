"""Mini simulateur Android : lit un APK et dessine ses écrans en HTML, sans Android.

Comme le simulateur iOS : rien n'est émulé, on réimplémente juste ce qu'il faut
du côté « système » (lecture des ressources, mise en page des vues) sur le Mac.

Usage : python3 simu.py app.apk [sortie.html]
"""
import html
import struct
import sys
import zipfile

# Un APK peut être piégé : chaque taille lue est vérifiée avant d'avancer, et
# aucun fichier de l'archive n'est décompressé au-delà de MAX_FILE.
MAX_FILE = 64 << 20
MAX_REF_HOPS = 20


def read_chunk_header(buf, off):
    ctype, header_size, size = struct.unpack_from('<HHI', buf, off)
    if size < 8 or header_size < 8 or header_size > size or size > len(buf) - off:
        raise ValueError(f'bloc invalide à l’octet {off}')  # sinon boucle infinie
    return ctype, header_size, size

# ---------- 1. Le pool de chaînes (partagé par le XML binaire et resources.arsc)

class Budget:
    """Texte qu'on accepte de décoder pour tout un APK, tous blocs confondus."""

    def __init__(self, limit=MAX_FILE):
        self.left = limit

    def spend(self, n):
        self.left -= n
        if self.left < 0:
            raise ValueError('APK : trop de texte à décoder')


def read_string_pool(buf, off, budget):
    _, header_size, chunk_size = read_chunk_header(buf, off)
    end = off + chunk_size
    count, _, flags, strings_start, _ = struct.unpack_from('<IIIII', buf, off + 8)
    if count > (chunk_size - header_size) // 4:
        raise ValueError('pool de chaînes : trop de chaînes annoncées')
    utf8 = flags & 0x100
    offsets = struct.unpack_from(f'<{count}I', buf, off + header_size)
    base = off + strings_start
    # Un APK piégé peut faire pointer des milliers d'entrées vers la même longue
    # chaîne : chaque position n'est décodée qu'une fois, et le total décodé sur
    # tout l'APK est plafonné, sinon quelques Mo suffiraient à remplir la mémoire.
    decoded, out = {}, []
    for o in offsets:
        if o not in decoded:
            p = base + o
            if utf8:
                # deux longueurs (en caractères puis en octets), 1 ou 2 octets chacune
                for _ in range(2):
                    n = buf[p]; p += 1
                    if n & 0x80:
                        n = ((n & 0x7F) << 8) | buf[p]; p += 1
                size, encoding = n, 'utf-8'
            else:
                n = struct.unpack_from('<H', buf, p)[0]; p += 2
                if n & 0x8000:
                    n = ((n & 0x7FFF) << 16) | struct.unpack_from('<H', buf, p)[0]; p += 2
                size, encoding = 2 * n, 'utf-16-le'
            if p + size > end:
                raise ValueError('pool de chaînes : chaîne hors du bloc')
            budget.spend(size)
            decoded[o] = buf[p:p + size].decode(encoding, 'replace')
        out.append(decoded[o])
    return out

# ---------- 2. Les valeurs typées (Res_value)

REF, STRING, DIMEN, INT_DEC, INT_HEX, BOOL = 0x01, 0x03, 0x05, 0x10, 0x11, 0x12
COLORS = range(0x1C, 0x20)
UNITS = ['px', 'dp', 'sp', 'pt', 'in', 'mm']
RADIX = [1 / (1 << 8), 1 / (1 << 15), 1 / (1 << 23), 1 / (1 << 31)]


def dimension(data):
    mantissa = struct.unpack('<i', struct.pack('<I', data & 0xFFFFFF00))[0]
    return mantissa * RADIX[(data >> 4) & 3], UNITS[data & 0xF]


def decode_value(dtype, data, strings):
    if dtype == STRING:
        return strings[data]
    if dtype == REF:
        return ('ref', data)
    if dtype == DIMEN:
        return dimension(data)
    if dtype in COLORS:
        return ('color', data)
    if dtype == BOOL:
        return data != 0
    if dtype in (INT_DEC, INT_HEX):
        return data
    if dtype == 0x04:  # float
        return struct.unpack('<f', struct.pack('<I', data))[0]
    return data

# ---------- 3. resources.arsc : la table id -> valeur

def read_resources(buf, budget):
    """Renvoie {id: [(type, nom, valeur), ...]}, une valeur par configuration (langue, version...)."""
    res = {}
    _, header_size, size = struct.unpack_from('<HHI', buf, 0)
    off = header_size
    global_strings = None
    while off < size:
        ctype, chs, csize = read_chunk_header(buf, off)
        if ctype == 0x0001:
            global_strings = read_string_pool(buf, off, budget)
        elif ctype == 0x0200:
            pkg_id = struct.unpack_from('<I', buf, off + 8)[0]
            type_off, _, key_off = struct.unpack_from('<III', buf, off + 268)
            if not (chs <= type_off < csize and chs <= key_off < csize):
                raise ValueError('paquet de ressources : pools hors du bloc')
            type_names = read_string_pool(buf, off + type_off, budget)
            keys = read_string_pool(buf, off + key_off, budget)
            p = off + chs
            while p < off + csize:
                t, ths, tsize = read_chunk_header(buf, p)
                if t == 0x0201:
                    _read_type_chunk(buf, p, ths, pkg_id, type_names, keys, global_strings, res)
                p += tsize
        off += csize
    return res


def _read_type_chunk(buf, p, ths, pkg_id, type_names, keys, strings, res):
    type_id, flags = buf[p + 8], buf[p + 9]
    count, entries_start = struct.unpack_from('<II', buf, p + 12)
    idx = p + ths
    if flags & 0x01:  # sparse : paires (index, offset/4)
        pairs = [struct.unpack_from('<HH', buf, idx + 4 * i) for i in range(count)]
        slots = [(i, o * 4) for i, o in pairs]
    elif flags & 0x02:  # offsets sur 16 bits, en multiples de 4
        raw = struct.unpack_from(f'<{count}H', buf, idx)
        slots = [(i, o * 4) for i, o in enumerate(raw) if o != 0xFFFF]
    else:
        raw = struct.unpack_from(f'<{count}I', buf, idx)
        slots = [(i, o) for i, o in enumerate(raw) if o != 0xFFFFFFFF]
    for entry_idx, o in slots:
        rid = (pkg_id << 24) | (type_id << 16) | entry_idx
        e = p + entries_start + o
        esize, eflags = struct.unpack_from('<HH', buf, e)
        if eflags & 0x0008:  # entrée compacte : clé dans size, type dans flags
            key, dtype, data = esize, eflags >> 8, struct.unpack_from('<I', buf, e + 4)[0]
        elif eflags & 0x0001:  # style ou tableau : pas géré
            continue
        else:
            key = struct.unpack_from('<I', buf, e + 4)[0]
            dtype, data = buf[e + 8 + 3], struct.unpack_from('<I', buf, e + 8 + 4)[0]
        res.setdefault(rid, []).append((type_names[type_id - 1], keys[key], decode_value(dtype, data, strings)))

# ---------- 4. Le XML binaire (AXML) -> arbre de dicts

def read_axml(buf, budget):
    """Renvoie la racine : {'tag', 'attrs': {nom: valeur}, 'children': []}."""
    _, header_size, size = struct.unpack_from('<HHI', buf, 0)
    off, strings, stack, root = header_size, [], [], None
    while off < size:
        ctype, chs, csize = read_chunk_header(buf, off)
        if ctype == 0x0001:
            strings = read_string_pool(buf, off, budget)
        elif ctype == 0x0102:  # début d'élément
            _, name, attr_start, attr_size, attr_count = struct.unpack_from('<IIHHH', buf, off + chs)
            node = {'tag': strings[name], 'attrs': {}, 'children': []}
            a = off + chs + attr_start
            for i in range(attr_count):
                _, aname, raw, _, _, dtype, data = struct.unpack_from('<IIIHBBI', buf, a + i * attr_size)
                node['attrs'][strings[aname]] = decode_value(dtype, data, strings)
            (stack[-1]['children'] if stack else []).append(node)
            root = root or node
            stack.append(node)
        elif ctype == 0x0103 and stack:  # fin d'élément
            stack.pop()
        off += csize
    return root

# ---------- 5. Le « système » : mise en page des vues en HTML

class Apk:
    def __init__(self, path):
        self.zip = zipfile.ZipFile(path)
        self.budget = Budget()
        self.res = read_resources(self.read('resources.arsc'), self.budget)
        self.manifest = read_axml(self.read('AndroidManifest.xml'), self.budget)

    def read(self, name):
        # zipfile s'arrête à la taille annoncée : la vérifier suffit contre une
        # « bombe zip » (quelques Mo qui se décompressent en plusieurs Go).
        if self.zip.getinfo(name).file_size > MAX_FILE:
            raise ValueError(f'{name} est trop gros')
        return self.zip.read(name)

    def resolve(self, v):
        # Une ressource peut pointer vers elle-même (A -> A, ou A -> B -> A).
        for _ in range(MAX_REF_HOPS):
            if not (isinstance(v, tuple) and v[0] == 'ref'):
                return v
            # ponytail: config par défaut seulement (la première), pas de choix de langue
            v = self.res.get(v[1], [(None, None, f'@0x{v[1]:08x}')])[0][2]
        return '@boucle'

    def layouts(self):
        # aapt2 range les layouts par version d'Android : la dernière est la plus complète
        return {vs[-1][1]: vs[-1][2] for vs in self.res.values() if vs[0][0] == 'layout'}

    def label(self):
        app = next(c for c in self.manifest['children'] if c['tag'] == 'application')
        return str(self.resolve(app['attrs'].get('label', self.manifest['attrs']['package'])))


def css_size(v):
    if isinstance(v, tuple) and len(v) == 2 and v[1] in UNITS:
        return f'{v[0]:g}px'  # 1dp = 1px CSS, comme un écran mdpi
    return None


def css_color(v):
    if isinstance(v, tuple) and v[0] == 'color':
        argb = v[1]
        return f'rgba({argb >> 16 & 255},{argb >> 8 & 255},{argb & 255},{(argb >> 24) / 255:.2f})'
    return None


def render(apk, node, parent_horizontal=False):
    a = {k: apk.resolve(v) for k, v in node['attrs'].items()}
    tag = node['tag'].split('.')[-1]
    style = []
    w, h = a.get('layout_width'), a.get('layout_height')
    if w == -1:  # match_parent
        style.append('align-self:stretch' if not parent_horizontal else 'flex:1')
    elif css_size(w) and not (parent_horizontal and isinstance(a.get('layout_weight'), (int, float))):
        style.append(f'width:{css_size(w)}')
    if css_size(h) and h[0] > 0:
        style.append(f'height:{css_size(h)}')
    weight = a.get('layout_weight')
    if isinstance(weight, (int, float)) and not isinstance(weight, bool) and weight > 0:
        style.append(f'flex:{weight:g}')
    if css_size(a.get('padding')):
        style.append(f'padding:{css_size(a["padding"])}')
    if css_color(a.get('background')):
        style.append(f'background:{css_color(a["background"])}')
    if css_color(a.get('textColor')):
        style.append(f'color:{css_color(a["textColor"])}')
    if css_size(a.get('textSize')):
        style.append(f'font-size:{css_size(a["textSize"])}')
    s = ';'.join(style)
    text = html.escape(str(a.get('text', '')))

    if tag in ('LinearLayout', 'FrameLayout', 'ScrollView', 'RelativeLayout', 'ConstraintLayout'):
        horizontal = a.get('orientation') == 0  # 0 = horizontal, 1 = vertical
        kids = ''.join(render(apk, c, horizontal) for c in node['children'])
        return f'<div class="view {"row" if horizontal else "col"}" style="{s}">{kids}</div>'
    if tag == 'Button':
        return f'<button style="{s}">{text}</button>'
    if tag == 'EditText':
        return f'<input style="{s}" placeholder="{html.escape(str(a.get("hint", "")))}">'
    if tag == 'TextView':
        return f'<div class="text" style="{s}">{text}</div>'
    if tag == 'ImageView':
        return f'<div class="img" style="{s}">image</div>'
    return f'<div class="unknown" style="{s}">&lt;{html.escape(tag)}&gt;</div>'


PAGE = """<!DOCTYPE html><meta charset="utf-8"><title>{title}</title>
<style>
body{{margin:0;background:#20242a;font-family:Roboto,system-ui,sans-serif;display:flex;gap:32px;
     padding:32px;flex-wrap:wrap;color:#ddd}}
.phone{{width:360px;height:740px;border-radius:36px;border:10px solid #0b0c0e;background:#fff;
       overflow:hidden;display:flex;flex-direction:column;color:#1d1d1d}}
.bar{{background:#0b0c0e;color:#fff;font-size:12px;padding:6px 16px}}
.appbar{{background:#1e6b52;color:#fff;padding:14px 16px;font-size:18px}}
.screen{{flex:1;display:flex;flex-direction:column;overflow:auto}}
.screen>.view{{flex:1}}
.view{{display:flex;gap:8px;box-sizing:border-box}} .row{{flex-direction:row}} .col{{flex-direction:column}}
button{{padding:10px;border:0;border-radius:20px;background:#e3e3e3;font-size:14px;text-transform:uppercase}}
input{{padding:10px 4px;border:0;border-bottom:2px solid #1e6b52;font-size:16px;background:transparent}}
.img{{background:repeating-linear-gradient(45deg,#ddd 0 10px,#eee 10px 20px);display:grid;place-items:center;color:#888}}
h2{{font-weight:400;font-size:14px;margin:0 0 8px}}
</style>
{phones}"""


def simulate(apk_path):
    apk = Apk(apk_path)
    phones = []
    for name, path in apk.layouts().items():
        root = read_axml(apk.read(path), apk.budget)
        phones.append(
            f'<div><h2>layout/{html.escape(name)}</h2><div class="phone"><div class="bar">12:00</div>'
            f'<div class="appbar">{html.escape(apk.label())}</div>'
            f'<div class="screen">{render(apk, root)}</div></div></div>')
    return PAGE.format(title=html.escape(apk.label()), phones=''.join(phones))


if __name__ == '__main__':
    out = sys.argv[2] if len(sys.argv) > 2 else 'screen.html'
    try:
        page = simulate(sys.argv[1])
    except (KeyError, struct.error, IndexError, ValueError, TypeError, AttributeError,
            StopIteration, RecursionError, UnicodeDecodeError, zipfile.BadZipFile) as error:
        sys.exit(f'APK invalide : {error}')
    with open(out, 'w') as f:
        f.write(page)
    print(f'écrit : {out}')

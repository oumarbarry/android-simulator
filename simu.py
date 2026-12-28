"""Mini simulateur Android : lit un APK et dessine ses écrans en HTML, sans Android.

Comme le simulateur iOS : rien n'est émulé, on réimplémente juste ce qu'il faut
du côté « système » (lecture des ressources, mise en page des vues) sur le Mac.

Usage :
  python3 simu.py app.apk [sortie.html]   dessine les écrans dans un fichier HTML
  python3 simu.py --run app.apk           lance l'app : http://localhost:8791, les boutons marchent
"""
import html
import json
import struct
import sys
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import dex

# Un APK peut être piégé : chaque taille lue est vérifiée avant d'avancer, et
# aucun fichier de l'archive n'est décompressé au-delà de MAX_FILE.
MAX_FILE = 64 << 20
MAX_DEX = 32               # fichiers classesN.dex (une grosse app en a moins de 10)
MAX_DEX_TOTAL = 128 << 20  # taille totale de ces fichiers une fois décompressés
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
        # Contre une « bombe zip » (quelques Mo qui se décompressent en plusieurs Go,
        # avec une taille annoncée mensongère) : lire exactement la taille annoncée.
        # zipfile ne décompresse alors jamais plus que ça. Sans taille, il décompresse
        # tout avant de couper. bzip2 et lzma décompressent tout quoi qu'il arrive :
        # refusés (Android ne les utilise jamais dans un APK).
        info = self.zip.getinfo(name)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f'{name} : compression inconnue d’Android')
        if info.file_size > MAX_FILE:
            raise ValueError(f'{name} est trop gros')
        with self.zip.open(info) as f:
            return f.read(info.file_size)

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
    if node.get('visibility') == 8:  # GONE
        return ''
    if node.get('visibility') == 4:  # INVISIBLE
        style.append('visibility:hidden')
    s = ';'.join(style)
    text = html.escape(str(a.get('text', '')))
    # Les vues de l'app qui tourne portent leur numéro : la page le renvoie au clic.
    v = f' data-v="{node["_v"]}"' if '_v' in node else ''

    if tag in ('LinearLayout', 'FrameLayout', 'ScrollView', 'RelativeLayout', 'ConstraintLayout'):
        horizontal = a.get('orientation') == 0  # 0 = horizontal, 1 = vertical
        kids = ''.join(render(apk, c, horizontal) for c in node['children'])
        return f'<div class="view {"row" if horizontal else "col"}"{v} style="{s}">{kids}</div>'
    if tag == 'Button':
        return f'<button{v} style="{s}">{text}</button>'
    if tag == 'EditText':
        return f'<input{v} style="{s}" value="{text}" placeholder="{html.escape(str(a.get("hint", "")))}">'
    if tag == 'TextView':
        return f'<div class="text"{v} style="{s}">{text}</div>'
    if tag == 'ImageView':
        return f'<div class="img"{v} style="{s}">image</div>'
    return f'<div class="unknown"{v} style="{s}">&lt;{html.escape(tag)}&gt;</div>'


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


# ---------- 6. Le système Android imité : ce que le code de l'app appelle

def java_str(vm, x):
    """String.valueOf(x) en Java."""
    if x is None:
        return 'null'
    if isinstance(x, bool):
        return 'true' if x else 'false'
    if isinstance(x, (int, str)):
        return str(x)
    if isinstance(x, dex.Obj):
        m, _ = vm.find(x.cls, 'toString', '()Ljava/lang/String;')
        return vm.run(m, [x]) if m else f'{x.cls[1:-1].replace("/", ".")}@{id(x) & 0xFFFFFF:x}'
    return x.toString() if hasattr(x, 'toString') else str(x)


def java_hash(text):
    h, units = 0, text.encode('utf-16-le')
    for unit in struct.unpack(f'<{len(units) // 2}H', units):
        h = (31 * h + unit) & 0xFFFFFFFF
    return dex.i32(h)


def with_type(sig, args):
    """Valeur Java -> Python selon le type déclaré : C (char), Z (booléen)."""
    params = sig[1:sig.index(')')]
    if params == 'C':
        return chr(args[0])
    if params == 'Z':
        return bool(args[0])
    return args[0]


STRING_METHODS = {
    'length': lambda t: len(t.encode('utf-16-le')) // 2,
    'isEmpty': lambda t: len(t) == 0,
    'trim': lambda t: t.strip(' \t\n\r\x0b\x0c\x00'),
    'toString': lambda t: t,
    'toUpperCase': lambda t, *_: t.upper(),
    'toLowerCase': lambda t, *_: t.lower(),
    'equals': lambda t, o: isinstance(o, str) and t == o,
    'equalsIgnoreCase': lambda t, o: isinstance(o, str) and t.lower() == o.lower(),
    'contains': lambda t, o: str(o) in t,
    'startsWith': lambda t, o: t.startswith(o),
    'endsWith': lambda t, o: t.endswith(o),
    'concat': lambda t, o: t + o,  # plafonné dans Natives.method
    'indexOf': lambda t, o: t.find(o if isinstance(o, str) else chr(o)),
    'charAt': lambda t, i: ord(t[i]) if 0 <= i < len(t) else (_ for _ in ()).throw(
        dex.JavaError(f'StringIndexOutOfBoundsException: {i}')),
    'substring': lambda t, a, b=None: t[a:b],
    'hashCode': java_hash,
}


class StringBuilder:
    JAVA = ('Ljava/lang/StringBuilder;', 'Ljava/lang/CharSequence;')

    def __init__(self, vm):
        self.vm, self.parts, self.size = vm, [], 0

    def init(self, sig, *args):
        if args and isinstance(args[0], str):
            self.vm.charge(len(args[0]))
            self.size += len(args[0])
            self.parts.append(args[0])

    def append(self, sig, *args):
        piece = java_str(self.vm, with_type(sig, args))
        self.vm.charge(len(piece))
        self.size += len(piece)
        self.parts.append(piece)
        return self

    def toString(self, sig=None):
        self.vm.charge(self.size)
        return ''.join(self.parts)

    def length(self, sig):
        return self.size


class View:
    JAVA = ('Landroid/view/View;',)

    def __init__(self, app, node):
        self.app, self.node, self.listener = app, node, None

    def setOnClickListener(self, sig, listener):
        self.listener = listener

    def setVisibility(self, sig, value):
        self.node['visibility'] = value

    def getVisibility(self, sig):
        return self.node.get('visibility', 0)

    def getId(self, sig):
        ref = self.node['attrs'].get('id')
        return ref[1] if isinstance(ref, tuple) else -1

    def setEnabled(self, sig, on):
        self.node['attrs']['enabled'] = bool(on)


class TextView(View):
    JAVA = ('Landroid/widget/TextView;',)

    def setText(self, sig, value):
        if isinstance(value, int) and sig == '(I)V':  # un identifiant de ressource : R.string.x
            value = self.app.apk.resolve(('ref', value))
        self.node['attrs']['text'] = java_str(self.app.vm, value)

    def getText(self, sig):
        return str(self.app.apk.resolve(self.node['attrs'].get('text', '')))

    def setHint(self, sig, value):
        self.node['attrs']['hint'] = self.app.apk.resolve(('ref', value)) if isinstance(value, int) else value


class Button(TextView):
    JAVA = ('Landroid/widget/Button;',)


class EditText(TextView):
    JAVA = ('Landroid/widget/EditText;',)


class Toast:
    JAVA = ('Landroid/widget/Toast;',)

    def __init__(self, app, text):
        self.app, self.text = app, text

    def show(self, sig):
        self.app.toasts.append(self.text)


class Activity:
    """La partie Android d'une Activity de l'app."""
    JAVA = ('Landroid/app/Activity;', 'Landroid/content/Context;')

    def __init__(self, app):
        self.app = app

    def init(self, sig, *args):
        pass

    def onCreate(self, sig, state):
        pass

    def setContentView(self, sig, layout):
        self.app.inflate(layout)

    def findViewById(self, sig, view_id):
        return self.app.find_view(view_id)

    def getString(self, sig, res_id):
        return str(self.app.apk.resolve(('ref', res_id)))

    def setTitle(self, sig, value):
        self.app.title = str(self.app.apk.resolve(('ref', value))) if isinstance(value, int) else java_str(self.app.vm, value)


VIEW_TYPES = {'TextView': TextView, 'Button': Button, 'EditText': EditText}


class Natives:
    """Ce que dex.VM demande au système : créer, appeler, tester un type."""

    def __init__(self, app):
        self.app = app

    def new(self, cls):
        if cls == 'Ljava/lang/Object;':
            return None
        if cls == 'Ljava/lang/StringBuilder;':
            return StringBuilder(self.app.vm)
        if cls == 'Landroid/app/Activity;':
            return Activity(self.app)
        raise dex.JavaError(f'classe du système pas encore imitée : {cls}')

    def is_instance(self, obj, t):
        if t in ('Ljava/lang/Object;',):
            return True
        if isinstance(obj, str):
            return t in ('Ljava/lang/String;', 'Ljava/lang/CharSequence;')
        return any(t in getattr(c, 'JAVA', ()) for c in type(obj).__mro__)

    def fields(self, obj):
        raise dex.JavaError(f'champ d’un objet du système : {obj}')

    def static_field(self, cls, name):
        raise dex.JavaError(f'champ du système pas encore imité : {cls}.{name}')

    def method(self, target, name, sig, args, this):
        if isinstance(target, str):
            fn = STRING_METHODS.get(name)
            if fn:
                self.app.vm.charge(len(target) + sum(len(a) for a in args if isinstance(a, str)))
                return fn(target, *args)
        elif name == '<init>':
            init = getattr(target, 'init', None)
            return init(sig, *args) if init else None
        else:
            fn = getattr(target, name, None)
            if callable(fn) and not name.startswith('_') and name not in ('init',):
                return fn(sig, *args)
        if name in ('toString', 'equals', 'hashCode'):
            return self.object_method(this, name, sig, args)
        raise dex.JavaError(f'méthode du système pas encore imitée : {name}{sig} sur {type(target).__name__}')

    def object_method(self, obj, name, sig, args):
        if name == '<init>':
            return None
        if name == 'toString':
            return java_str(self.app.vm, obj) if not isinstance(obj, dex.Obj) else \
                f'{obj.cls[1:-1].replace("/", ".")}@{id(obj) & 0xFFFFFF:x}'
        if name == 'equals':
            return obj is args[0]
        if name == 'hashCode':
            return id(obj) & 0x7FFFFFFF
        raise dex.JavaError(f'méthode de java.lang.Object pas encore imitée : {name}{sig}')

    def static(self, cls, name, sig, args):
        app = self.app
        if cls == 'Landroid/widget/Toast;' and name == 'makeText':
            text = app.apk.resolve(('ref', args[1])) if sig.startswith('(Landroid/content/Context;I') else args[1]
            return Toast(app, java_str(app.vm, text))
        if cls == 'Ljava/lang/String;' and name == 'valueOf':
            return java_str(app.vm, with_type(sig, args))
        if cls == 'Ljava/lang/Integer;' and name == 'valueOf' and sig.startswith('(I'):
            return args[0]
        if cls == 'Ljava/lang/Integer;' and name == 'parseInt':
            try:
                return dex.i32(int(args[0].strip()))
            except ValueError:
                raise dex.JavaError(f'NumberFormatException: "{args[0]}"')
        if cls == 'Ljava/lang/Integer;' and name == 'toString':
            return str(args[0])
        if cls == 'Landroid/text/TextUtils;' and name == 'isEmpty':
            return args[0] is None or len(args[0]) == 0
        if cls == 'Landroid/util/Log;':
            print(f'Log.{name} {args[0]}: {args[1]}')
            return 0
        raise dex.JavaError(f'méthode du système pas encore imitée : {cls}->{name}{sig}')


class App:
    """Une app qui tourne : son code, son écran, ses messages."""

    def __init__(self, apk_path):
        self.apk = Apk(apk_path)
        # Chaque fichier est déjà plafonné à MAX_FILE : le total l'est aussi, sinon
        # un APK piégé avec cent classesN.dex ferait charger cent fois le plafond.
        entries, names = set(self.apk.zip.namelist()), []
        while (n := f'classes{len(names) + 1 if names else ""}.dex') in entries:
            names.append(n)
        if len(names) > MAX_DEX or sum(self.apk.zip.getinfo(n).file_size for n in names) > MAX_DEX_TOTAL:
            raise ValueError('APK : trop de code à charger')
        self.vm = dex.VM([self.apk.read(n) for n in names], Natives(self))
        self.root, self.views, self.toasts = None, [], []
        self.title = self.apk.label()
        self.error = None

    def launcher_activity(self):
        package = self.apk.manifest['attrs']['package']
        app = next(c for c in self.apk.manifest['children'] if c['tag'] == 'application')
        for activity in app['children']:
            if activity['tag'] != 'activity':
                continue
            actions = [a['attrs'].get('name') for f in activity['children'] if f['tag'] == 'intent-filter'
                       for a in f['children'] if a['tag'] == 'action']
            if 'android.intent.action.MAIN' in actions:
                name = activity['attrs']['name']
                name = package + name if name.startswith('.') else name
                return 'L' + name.replace('.', '/') + ';'
        raise ValueError('aucune activité de lancement dans le manifeste')

    def start(self):
        self.guard(self._start)

    def _start(self):
        name = self.launcher_activity()
        activity = self.vm.new(name)
        init, _ = self.vm.find(name, '<init>', '()V')
        if init:
            self.vm.run(init, [activity])
        self.vm.call(activity, 'onCreate', '(Landroid/os/Bundle;)V', [None])

    def guard(self, fn):
        """Comme Android : une exception non rattrapée arrête l'app, avec un message."""
        self.vm.steps = self.vm.allocated = 0
        try:
            fn()
        except dex.JavaError as error:
            self.error = str(error)
        except Exception as error:  # bytecode mal formé : l'app plante, pas le simulateur
            self.error = f'bytecode invalide ({type(error).__name__}: {error})'

    def inflate(self, layout_id):
        entries = self.apk.res.get(layout_id)
        if not entries or entries[0][0] != 'layout':
            raise dex.JavaError(f'layout introuvable : 0x{layout_id:08x}')
        self.root = read_axml(self.apk.read(entries[-1][2]), self.apk.budget)
        self.views = []

        def walk(node):
            node['_v'] = len(self.views)
            self.views.append(VIEW_TYPES.get(node['tag'].split('.')[-1], View)(self, node))
            for child in node['children']:
                walk(child)
        walk(self.root)

    def find_view(self, view_id):
        return next((v for v in self.views if v.node['attrs'].get('id') == ('ref', view_id)), None)

    def click(self, index, inputs):
        if self.error:
            return
        for i, value in inputs.items():  # ce que l'utilisateur a tapé dans les champs
            if 0 <= i < len(self.views) and isinstance(self.views[i], EditText):
                self.views[i].node['attrs']['text'] = str(value)[:10_000]
        if 0 <= index < len(self.views) and self.views[index].listener is not None:
            view = self.views[index]
            self.guard(lambda: self.vm.call(view.listener, 'onClick', '(Landroid/view/View;)V', [view]))

    def screen(self):
        if self.error:
            return f'<div class="crash"><b>{html.escape(self.title)} s’est arrêtée.</b><br>{html.escape(self.error)}</div>'
        return render(self.apk, self.root) if self.root else ''


RUN_PAGE = """<!DOCTYPE html><meta charset="utf-8"><title>{title}</title>
<style>
body{{margin:0;background:#20242a;font-family:Roboto,system-ui,sans-serif;display:grid;place-items:center;
     min-height:100vh;color:#ddd}}
.phone{{width:360px;height:740px;border-radius:36px;border:10px solid #0b0c0e;background:#fff;
       overflow:hidden;display:flex;flex-direction:column;color:#1d1d1d;position:relative}}
.bar{{background:#0b0c0e;color:#fff;font-size:12px;padding:6px 16px}}
.appbar{{background:#1e6b52;color:#fff;padding:14px 16px;font-size:18px}}
.screen{{flex:1;display:flex;flex-direction:column;overflow:auto}}
.screen>.view{{flex:1}}
.view{{display:flex;gap:8px;box-sizing:border-box}} .row{{flex-direction:row}} .col{{flex-direction:column}}
button{{padding:10px;border:0;border-radius:20px;background:#e3e3e3;font-size:14px;text-transform:uppercase;cursor:pointer}}
button:active{{filter:brightness(.9)}}
input{{padding:10px 4px;border:0;border-bottom:2px solid #1e6b52;font-size:16px;background:transparent}}
.img{{background:repeating-linear-gradient(45deg,#ddd 0 10px,#eee 10px 20px);display:grid;place-items:center;color:#888}}
.crash{{margin:auto;padding:24px;text-align:center;line-height:1.5}}
#toast{{position:absolute;left:50%;bottom:48px;transform:translateX(-50%);background:#323232;color:#fff;
       padding:10px 16px;border-radius:20px;font-size:14px;opacity:0;transition:opacity .2s;pointer-events:none}}
#toast.show{{opacity:1}}
</style>
<div class="phone"><div class="bar">12:00</div><div class="appbar">{title}</div>
<div class="screen">{screen}</div><div id="toast" role="status"></div></div>
<script>
const screen = document.querySelector('.screen')
document.addEventListener('click', async e => {{
  const target = e.target.closest('[data-v]')
  if (!target || target.tagName === 'INPUT') return
  const inputs = {{}}
  for (const i of screen.querySelectorAll('input[data-v]')) inputs[i.dataset.v] = i.value
  const res = await fetch('/click', {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ view: Number(target.dataset.v), inputs }}) }})
  const out = await res.json()
  screen.innerHTML = out.screen
  document.title = out.title
  document.querySelector('.appbar').textContent = out.title
  for (const text of out.toasts) toast(text)
}})
let timer
function toast(text) {{
  const t = document.getElementById('toast')
  t.textContent = text
  t.classList.add('show')
  clearTimeout(timer)
  timer = setTimeout(() => t.classList.remove('show'), 2500)
}}
</script>"""


def script_json(value):
    """JSON à placer dans une balise <script> : le texte de l'app ne doit pas pouvoir la fermer."""
    return json.dumps(value).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def serve(apk_path, port=8791):
    app = App(apk_path)
    app.start()
    allowed = {f'localhost:{port}', f'127.0.0.1:{port}'}

    class Handler(BaseHTTPRequestHandler):
        def send(self, code, body, kind):
            data = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            # Une page d'un autre site qui ferait pointer son nom vers cette machine est refusée.
            if self.headers.get('Host') not in allowed:
                self.send(403, 'refusé', 'text/plain; charset=utf-8')
                return False
            return True

        def do_GET(self):
            if not self.allowed():
                return
            if self.path != '/':
                return self.send(404, 'introuvable', 'text/plain; charset=utf-8')
            toasts, app.toasts = app.toasts, []
            page = RUN_PAGE.format(title=html.escape(app.title), screen=app.screen())
            if toasts:
                page += f'<script>toast({script_json(toasts[-1])})</script>'
            self.send(200, page, 'text/html; charset=utf-8')

        def do_POST(self):
            if not self.allowed():
                return
            if self.path != '/click' or self.headers.get('Origin') not in (f'http://{h}' for h in allowed):
                return self.send(403, 'refusé', 'text/plain; charset=utf-8')
            try:
                size = int(self.headers.get('Content-Length', 0))
                if not 0 < size <= 1 << 20:
                    raise ValueError('taille')
                event = json.loads(self.rfile.read(size))
                inputs = {int(k): v for k, v in event.get('inputs', {}).items()}
                app.click(int(event['view']), inputs)
            except (ValueError, KeyError, TypeError, AttributeError):
                return self.send(400, 'requête invalide', 'text/plain; charset=utf-8')
            toasts, app.toasts = app.toasts, []
            self.send(200, json.dumps({'screen': app.screen(), 'title': app.title, 'toasts': toasts}),
                      'application/json')

        def log_message(self, *args):
            pass

    print(f'{app.title} tourne : http://localhost:{port}')
    HTTPServer(('127.0.0.1', port), Handler).serve_forever()


if __name__ == '__main__':
    if sys.argv[1:2] == ['--run']:
        try:
            serve(sys.argv[2])
        except (KeyError, struct.error, IndexError, ValueError, zipfile.BadZipFile) as error:
            sys.exit(f'APK invalide : {error}')
        except KeyboardInterrupt:
            sys.exit(0)
    out = sys.argv[2] if len(sys.argv) > 2 else 'screen.html'
    try:
        page = simulate(sys.argv[1])
    except (KeyError, struct.error, IndexError, ValueError, TypeError, AttributeError,
            StopIteration, RecursionError, UnicodeDecodeError, zipfile.BadZipFile) as error:
        sys.exit(f'APK invalide : {error}')
    with open(out, 'w') as f:
        f.write(page)
    print(f'écrit : {out}')

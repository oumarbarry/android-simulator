# Lit un fichier classes.dex et exécute son bytecode Dalvik, instruction par instruction.
#
# Dalvik est la machine virtuelle d'Android : le code Java d'une app est compilé
# en bytecode Dalvik (le fichier classes.dex de l'APK). Ici on le lit et on
# l'exécute en Python. Ce qui appartient à Android (Activity, TextView...) ou à
# Java (String, StringBuilder...) n'est pas dans le .dex : c'est le simulateur
# qui l'imite, en Python, à travers un objet « natives ».
#
# Référence du format : https://source.android.com/docs/core/runtime/dex-format
# Référence des instructions : https://source.android.com/docs/core/runtime/dalvik-bytecode

import struct

NO_INDEX = 0xFFFFFFFF
MAX_STEPS = 2_000_000   # instructions par événement : une boucle infinie ne bloque pas tout
MAX_DEPTH = 200         # appels imbriqués
MAX_ARRAY = 1 << 20     # éléments par tableau
MAX_ALLOC = 64 << 20    # octets de textes et tableaux créés par événement
MAX_LOAD = 64 << 20     # texte et code décodés à la lecture du fichier
MAX_HIERARCHY = 64      # profondeur d'héritage (Android en compte rarement plus de 10)


class JavaError(Exception):
    """Ce que l'app ferait planter sur un vrai téléphone (exception non rattrapée)."""


def i32(x):
    x &= 0xFFFFFFFF
    return x - (1 << 32) if x >> 31 else x


def i64(x):
    x &= 0xFFFFFFFFFFFFFFFF
    return x - (1 << 64) if x >> 63 else x


def s(bits, n):  # entier signé sur n bits
    return bits - (1 << n) if bits >> (n - 1) & 1 else bits


def f32(bits):
    return struct.unpack('<f', struct.pack('<I', bits & 0xFFFFFFFF))[0]


def f32bits(x):
    return i32(struct.unpack('<I', struct.pack('<f', x))[0])


def f64(bits):
    return struct.unpack('<d', struct.pack('<Q', bits & 0xFFFFFFFFFFFFFFFF))[0]


def f64bits(x):
    return i64(struct.unpack('<Q', struct.pack('<d', x))[0])


def to_int(x, bits):  # conversion Java d'un flottant : tronque, sature, NaN -> 0
    if x != x:
        return 0
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    return hi if x >= hi else lo if x <= lo else int(x)


# ---------- 1. Lecture du fichier

def uleb128(buf, off):
    result = shift = 0
    while True:
        b = buf[off]
        off += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, off
        shift += 7
        if shift > 35:
            raise ValueError('dex : entier mal formé')


def mutf8(raw):
    # Java code \0 en C0 80 et les emoji en paires de substituts UTF-16 (« CESU-8 »).
    text = raw.replace(b'\xc0\x80', b'\x00').decode('utf-8', 'surrogatepass')
    return text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


class Method:
    def __init__(self, cls, name, sig, shorty, static, code, dex):
        self.cls, self.name, self.sig, self.shorty, self.static = cls, name, sig, shorty, static
        self.dex = dex  # les index du bytecode renvoient aux tables de son propre fichier
        self.registers = self.ins = 0
        self.insns = ()
        if code:
            self.registers, self.ins, _, tries = code[:4]
            self.insns = code[4]
            self.has_tries = tries > 0

    def __repr__(self):
        return f'{self.cls}->{self.name}{self.sig}'


class DexClass:
    def __init__(self, name, superclass, interfaces):
        self.name, self.superclass, self.interfaces = name, superclass, interfaces
        self.methods = {}        # (nom, signature) -> Method
        self.statics = {}        # nom du champ -> valeur
        self.initialized = False


class Dex:
    def __init__(self, buf, left=MAX_LOAD):
        if buf[:4] != b'dex\n':
            raise ValueError("classes.dex : ce n'est pas un fichier dex")
        self.buf = buf
        # Un fichier piégé peut faire pointer mille entrées vers le même gros bloc :
        # chaque bloc n'est décodé qu'une fois et le total décodé est plafonné.
        self.left, self.cache = left, {}
        u32 = lambda off: struct.unpack_from('<I', buf, off)[0]
        sizes = struct.unpack_from('<12I', buf, 0x38)
        (n_str, o_str, n_type, o_type, n_proto, o_proto,
         n_field, o_field, n_meth, o_meth, n_cls, o_cls) = sizes
        if any(n > len(buf) for n in sizes[0::2]):
            raise ValueError('classes.dex : tailles incohérentes')

        self.strings = [self.once(('str', u32(o_str + 4 * i)), self.read_string) for i in range(n_str)]
        self.types = [self.strings[u32(o_type + 4 * i)] for i in range(n_type)]

        self.protos = []
        for i in range(n_proto):
            shorty, ret, params_off = struct.unpack_from('<III', buf, o_proto + 12 * i)
            params = self.type_list(params_off)
            if len(params) > 255:  # limite de Java
                raise ValueError('classes.dex : trop de paramètres')
            sig = self.once(('sig', (params_off, ret)), lambda key, p=params: self.signature(p, key[1]))
            self.protos.append((self.strings[shorty], sig))

        self.fields = []   # (classe, nom)
        for i in range(n_field):
            cls, _, name = struct.unpack_from('<HHI', buf, o_field + 8 * i)
            self.fields.append((self.types[cls], self.strings[name]))

        self.method_ids = []  # (classe, nom, signature, shorty)
        for i in range(n_meth):
            cls, proto, name = struct.unpack_from('<HHI', buf, o_meth + 8 * i)
            shorty, sig = self.protos[proto]
            self.method_ids.append((self.types[cls], self.strings[name], sig, shorty))

        self.classes = {}
        for i in range(n_cls):
            (cls, _, sup, ifaces, _, _, data_off, _) = struct.unpack_from('<8I', buf, o_cls + 32 * i)
            c = DexClass(self.types[cls], None if sup == NO_INDEX else self.types[sup], self.type_list(ifaces))
            if data_off:
                self.read_class_data(c, data_off)
            self.classes[c.name] = c
        check_hierarchy(self.classes)
        # ponytail: les valeurs initiales des champs static final (static_values) ne
        # sont pas lues ; <clinit> couvre le reste. À ajouter si une app en dépend.

    def once(self, key, read):
        if key not in self.cache:
            value, size = read(key[1])
            self.left -= size
            if self.left < 0:
                raise ValueError('classes.dex : trop de données à décoder')
            self.cache[key] = value
        return self.cache[key]

    def signature(self, params, ret):
        size = sum(map(len, params)) + len(self.types[ret]) + 2
        if size > self.left:  # vérifié avant de construire le texte, pas après
            raise ValueError('classes.dex : trop de données à décoder')
        return f'({"".join(params)}){self.types[ret]}', size

    def read_string(self, off):
        _, start = uleb128(self.buf, off)
        end = self.buf.index(b'\x00', start)
        return mutf8(self.buf[start:end]), end - start + 1

    def type_list(self, off):
        if not off:
            return []

        def read(off):
            n = struct.unpack_from('<I', self.buf, off)[0]
            return [self.types[t] for t in struct.unpack_from(f'<{n}H', self.buf, off + 4)], 2 * n + 4
        return self.once(('types', off), read)

    def read_class_data(self, c, off):
        counts = []
        for _ in range(4):
            n, off = uleb128(self.buf, off)
            counts.append(n)
        for _ in range(counts[0] + counts[1]):  # champs : rien à garder, ils naissent à l'usage
            _, off = uleb128(self.buf, off)
            _, off = uleb128(self.buf, off)
        for group in counts[2:]:  # méthodes directes, puis virtuelles
            idx = 0
            for _ in range(group):
                diff, off = uleb128(self.buf, off)
                access, off = uleb128(self.buf, off)
                code_off, off = uleb128(self.buf, off)
                idx += diff
                _, name, sig, shorty = self.method_ids[idx]
                code = self.once(('code', code_off), self.read_code) if code_off else None
                c.methods[(name, sig)] = Method(c.name, name, sig, shorty, bool(access & 0x8), code, self)

    def read_code(self, off):
        regs, ins, outs, tries, _, n = struct.unpack_from('<4HII', self.buf, off)
        if n > len(self.buf):
            raise ValueError('classes.dex : code trop long')
        return (regs, ins, outs, tries, struct.unpack_from(f'<{n}H', self.buf, off + 16)), 2 * n


def check_hierarchy(classes):
    # Une classe qui hérite d'elle-même (A -> B -> A) ferait tourner l'interpréteur sans fin.
    # Chaque classe n'est parcourue qu'une fois et garde sa vraie profondeur :
    # le contrôle reste rapide et ne dépend pas de l'ordre des classes dans le fichier.
    depth = {}
    for c in classes.values():
        chain, name = [], c.name
        while name in classes and name not in depth:
            if name in chain:
                raise ValueError(f'classes.dex : héritage en boucle autour de {name}')
            chain.append(name)
            if len(chain) > MAX_HIERARCHY:
                raise ValueError('classes.dex : héritage trop profond')
            name = classes[name].superclass
        base = depth.get(name, 0)
        for k, n in enumerate(reversed(chain), 1):
            depth[n] = base + k
            if depth[n] > MAX_HIERARCHY:
                raise ValueError('classes.dex : héritage trop profond')


def load_all(bufs):
    """Une grosse app découpe son code en classes.dex, classes2.dex... Comme Android,
    on les lit dans l'ordre et la première définition d'une classe gagne. Le plafond de
    décodage est partagé : cent petits fichiers ne valent pas cent plafonds."""
    dexes, left, classes = [], MAX_LOAD, {}
    for buf in bufs:
        d = Dex(buf, left)
        left = d.left
        dexes.append(d)
        for name, c in d.classes.items():
            classes.setdefault(name, c)
    check_hierarchy(classes)  # une boucle peut traverser deux fichiers
    return dexes, classes


# ---------- 2. Les objets de l'app

class Obj:
    """Une instance d'une classe de l'app. `peer` porte la partie Android imitée
    quand la classe hérite d'une classe du système (une Activity, par exemple)."""

    def __init__(self, cls, peer=None):
        self.cls, self.fields, self.peer = cls, {}, peer

    def __repr__(self):
        return f'<{self.cls}>'


class ClassRef:
    def __init__(self, name):
        self.name = name


# ---------- 3. L'interpréteur

BINOPS = ['add', 'sub', 'mul', 'div', 'rem', 'and', 'or', 'xor', 'shl', 'shr', 'ushr']


def int_op(op, a, b, bits):
    wrap = i32 if bits == 32 else i64
    if op in ('div', 'rem'):
        if b == 0:
            raise JavaError('ArithmeticException: divide by zero')
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)  # Java tronque vers 0
        return wrap(q if op == 'div' else a - q * b)
    if op in ('shl', 'shr', 'ushr'):
        b &= bits - 1
        if op == 'ushr':
            return wrap((a & ((1 << bits) - 1)) >> b)
        return wrap(a << b if op == 'shl' else a >> b)
    return wrap({'add': a + b, 'sub': a - b, 'mul': a * b, 'and': a & b, 'or': a | b, 'xor': a ^ b}[op])


def float_op(op, a, b):
    import math
    if op == 'rem':
        return math.fmod(a, b) if b != 0 and a == a and b == b and not math.isinf(a) else math.nan
    if op == 'div':
        if b == 0:
            return math.nan if a == 0 or a != a else math.copysign(math.inf, a) * math.copysign(1, b)
        return a / b
    return {'add': a + b, 'sub': a - b, 'mul': a * b}[op]


class VM:
    def __init__(self, bufs, natives):
        self.dexes, self.classes = load_all(bufs)
        self.natives = natives
        self.steps = self.depth = self.allocated = 0

    def charge(self, size):
        """Compte la mémoire créée pendant l'événement en cours (remis à zéro avec steps)."""
        self.allocated += size
        if self.allocated > MAX_ALLOC:
            raise JavaError('OutOfMemoryError')

    # --- classes et méthodes

    def app_class(self, name):
        return self.classes.get(name)

    def ensure_init(self, name):
        c = self.app_class(name)
        if c and not c.initialized:
            c.initialized = True
            clinit = c.methods.get(('<clinit>', '()V'))
            if clinit:
                self.run(clinit, [])

    def find(self, cls_name, name, sig):
        """Cherche une méthode dans la classe puis ses parents. Renvoie (méthode de
        l'app, None) ou (None, nom de la première classe système rencontrée)."""
        while cls_name:
            c = self.app_class(cls_name)
            if not c:
                return None, cls_name
            m = c.methods.get((name, sig))
            if m and m.insns:
                return m, None
            cls_name = c.superclass
        return None, None

    def is_instance(self, obj, type_name):
        if obj is None:
            return False
        if isinstance(obj, Obj):
            todo, seen = [obj.cls], set()
            while todo:
                n = todo.pop()
                if n in seen:  # une interface peut être atteinte par deux chemins
                    continue
                seen.add(n)
                if n == type_name:
                    return True
                c = self.app_class(n)
                if c:
                    todo += [c.superclass] + c.interfaces if c.superclass else c.interfaces
                elif obj.peer is not None and self.natives.is_instance(obj.peer, type_name):
                    return True
            return type_name == 'Ljava/lang/Object;'
        return self.natives.is_instance(obj, type_name)

    def new(self, cls_name):
        self.ensure_init(cls_name)
        if self.app_class(cls_name):
            root = cls_name
            while self.app_class(root):
                root = self.app_class(root).superclass
            return Obj(cls_name, self.natives.new(root) if root else None)
        return self.natives.new(cls_name)

    def call(self, obj, name, sig, args):
        """Appelle une méthode d'objet depuis le système (un clic qui appelle onClick)."""
        m, _ = self.find(obj.cls, name, sig) if isinstance(obj, Obj) else (None, None)
        if m is None:
            raise JavaError(f'{obj} ne répond pas à {name}{sig}')
        return self.run(m, [obj] + list(args))

    def invoke(self, dex, kind, method_idx, regs, frame):
        cls_name, name, sig, shorty = dex.method_ids[method_idx]
        raw = [frame[r] for r in regs]
        # Les long et double occupent deux registres : les natives n'en veulent qu'un.
        values, i = [], 0
        if kind != 'static':
            values.append(raw[0])
            i = 1
        for t in shorty[1:]:
            values.append(raw[i])
            i += 2 if t in 'JD' else 1

        if kind == 'static':
            self.ensure_init(cls_name)
            c = self.app_class(cls_name)
            if c:
                m, _ = self.find(cls_name, name, sig)
                if m is None:
                    raise JavaError(f'méthode introuvable : {cls_name}->{name}{sig}')
                return self.run(m, raw)
            return self.natives.static(cls_name, name, sig, values)

        this = raw[0]
        if this is None:
            raise JavaError(f'NullPointerException: {name}{sig} appelé sur null')
        if kind == 'direct':
            start = cls_name
        elif kind == 'super':
            start = cls_name  # d8 y met déjà la classe parente
        else:
            start = this.cls if isinstance(this, Obj) else None
        if start is not None:
            if kind == 'direct':
                c = self.app_class(start)
                m = c.methods.get((name, sig)) if c else None
                m = m if m and m.insns else None
            else:
                m, _ = self.find(start, name, sig)
            if m is not None:
                return self.run(m, raw)
        target = this.peer if isinstance(this, Obj) else this
        if target is None:  # hérite de java.lang.Object seul
            return self.natives.object_method(this, name, sig, values[1:])
        return self.natives.method(target, name, sig, values[1:], this)

    # --- exécution

    def run(self, m, args):
        if self.depth >= MAX_DEPTH:
            raise JavaError('StackOverflowError')
        self.depth += 1
        try:
            return self._run(m, args)
        finally:
            self.depth -= 1

    def _run(self, m, args):
        if not m.insns:
            raise JavaError(f'méthode sans code : {m}')
        code, dex = m.insns, m.dex
        r = [None] * m.registers
        r[m.registers - m.ins:] = args[:m.ins]
        pc, result = 0, None
        n = len(code)
        while True:
            self.steps += 1
            if self.steps > MAX_STEPS:
                raise JavaError('trop d’instructions : boucle infinie ?')
            if pc >= n:
                raise JavaError(f'saut hors du code dans {m}')
            w = code[pc]
            op, a8, a4, b4 = w & 0xFF, w >> 8, (w >> 8) & 0xF, w >> 12
            u = lambda k: code[pc + k]

            if op == 0x00:                      # nop (ou données d'un switch : jamais atteintes)
                pc += 1
            elif 0x01 <= op <= 0x09:            # move*
                kind = (op - 1) % 3             # 0 : vA,vB 4 bits ; 1 : /from16 ; 2 : /16
                dst, src, size = [(a4, b4, 1), (a8, u(1), 2), (u(1), u(2), 3)][kind]
                r[dst] = r[src]
                if 0x04 <= op <= 0x06:
                    r[dst + 1] = None
                pc += size
            elif op in (0x0A, 0x0B, 0x0C):      # move-result*
                r[a8] = result
                pc += 1
            elif op == 0x0D:
                raise JavaError('move-exception : try/catch pas encore géré')
            elif op == 0x0E:
                return None
            elif op in (0x0F, 0x10, 0x11):
                return r[a8]
            elif op == 0x12:
                r[a4] = s(b4, 4); pc += 1
            elif op == 0x13:
                r[a8] = s(u(1), 16); pc += 2
            elif op == 0x14:
                r[a8] = i32(u(1) | u(2) << 16); pc += 3
            elif op == 0x15:
                r[a8] = i32(u(1) << 16); pc += 2
            elif op == 0x16:
                r[a8] = s(u(1), 16); r[a8 + 1] = None; pc += 2
            elif op == 0x17:
                r[a8] = i32(u(1) | u(2) << 16); r[a8 + 1] = None; pc += 3
            elif op == 0x18:
                r[a8] = i64(u(1) | u(2) << 16 | u(3) << 32 | u(4) << 48); r[a8 + 1] = None; pc += 5
            elif op == 0x19:
                r[a8] = i64(u(1) << 48); r[a8 + 1] = None; pc += 2
            elif op == 0x1A:
                r[a8] = dex.strings[u(1)]; pc += 2
            elif op == 0x1B:
                r[a8] = dex.strings[u(1) | u(2) << 16]; pc += 3
            elif op == 0x1C:
                r[a8] = ClassRef(dex.types[u(1)]); pc += 2
            elif op in (0x1D, 0x1E):            # monitor-enter/exit : un seul fil ici
                pc += 1
            elif op == 0x1F:                    # check-cast
                t = dex.types[u(1)]
                if r[a8] is not None and not self.is_instance(r[a8], t):
                    raise JavaError(f'ClassCastException: {r[a8]} n’est pas {t}')
                pc += 2
            elif op == 0x20:
                r[a4] = int(self.is_instance(r[b4], dex.types[u(1)])); pc += 2
            elif op == 0x21:
                if r[b4] is None:
                    raise JavaError('NullPointerException: longueur d’un tableau null')
                r[a4] = len(r[b4]); pc += 1
            elif op == 0x22:
                r[a8] = self.new(dex.types[u(1)]); pc += 2
            elif op == 0x23:
                size = r[b4]
                if size < 0 or size > MAX_ARRAY:
                    raise JavaError(f'tableau de taille {size} refusé')
                self.charge(size)
                elem = dex.types[u(1)][1:]
                r[a4] = [0 if elem in 'ZBSCIJFD' else None] * size if elem else []
                pc += 2
            elif op in (0x24, 0x25):            # filled-new-array
                count = b4 if op == 0x24 else a8
                regs = [u(2) >> (4 * k) & 0xF for k in range(min(count, 4))] + ([a4] if count == 5 else []) \
                    if op == 0x24 else list(range(u(2), u(2) + count))
                result = [r[x] for x in regs]
                pc += 3
            elif op == 0x26:                    # fill-array-data
                p = pc + s(u(1) | u(2) << 16, 32)
                width, size = code[p + 1], code[p + 2] | code[p + 3] << 16
                data = struct.pack(f'<{(width * size + 1) // 2}H', *code[p + 4:p + 4 + (width * size + 1) // 2])
                fmt = {1: 'b', 2: 'h', 4: 'i', 8: 'q'}[width]
                arr = r[a8]
                arr[:size] = list(struct.unpack_from(f'<{size}{fmt}', data))
                pc += 3
            elif op == 0x27:
                raise JavaError(f'exception lancée : {r[a8]}')
            elif op == 0x28:
                pc += s(a8, 8)
            elif op == 0x29:
                pc += s(u(1), 16)
            elif op == 0x2A:
                pc += s(u(1) | u(2) << 16, 32)
            elif op in (0x2B, 0x2C):            # packed-switch, sparse-switch
                p = pc + s(u(1) | u(2) << 16, 32)
                size, key = code[p + 1], r[a8]
                if op == 0x2B:
                    first = s(code[p + 2] | code[p + 3] << 16, 32)
                    i = key - first
                    targets = p + 4
                else:
                    keys = [s(code[p + 2 + 2 * k] | code[p + 3 + 2 * k] << 16, 32) for k in range(size)]
                    i = keys.index(key) if key in keys else -1
                    targets = p + 2 + 2 * size
                if 0 <= i < size:
                    pc += s(code[targets + 2 * i] | code[targets + 2 * i + 1] << 16, 32)
                else:
                    pc += 3
            elif 0x2D <= op <= 0x31:            # cmp*
                b, c = r[u(1) & 0xFF], r[u(1) >> 8]
                if op <= 0x30:
                    b, c = (f32(b), f32(c)) if op <= 0x2E else (f64(b), f64(c))
                    if b != b or c != c:
                        r[a8] = -1 if op in (0x2D, 0x2F) else 1
                        pc += 2
                        continue
                r[a8] = (b > c) - (b < c)
                pc += 2
            elif 0x32 <= op <= 0x3D:            # if-*
                if op <= 0x37:
                    x, y = r[a4], r[b4]
                else:
                    x, y = r[a8], 0
                    if not isinstance(x, int):  # objet : 0 s'il est null, 1 sinon
                        x = int(x is not None)
                same = x == y if isinstance(x, int) and isinstance(y, int) else x is y
                ok = [same, not same, None, None, None, None][(op - 0x32) % 6]
                if ok is None:
                    ok = [x < y, x >= y, x > y, x <= y][(op - 0x32) % 6 - 2]
                pc += s(u(1), 16) if ok else 2
            elif 0x44 <= op <= 0x51:            # aget*, aput*
                arr, i = r[u(1) & 0xFF], r[u(1) >> 8]
                if arr is None:
                    raise JavaError('NullPointerException: tableau null')
                if not 0 <= i < len(arr):
                    raise JavaError(f'ArrayIndexOutOfBoundsException: {i}')
                if op <= 0x4A:
                    r[a8] = arr[i]
                    if op == 0x45:
                        r[a8 + 1] = None
                else:
                    arr[i] = r[a8]
                pc += 2
            elif 0x52 <= op <= 0x5F:            # iget*, iput*
                obj = r[b4]
                _, fname = dex.fields[u(1)]
                if obj is None:
                    raise JavaError(f'NullPointerException: champ {fname} de null')
                fields = obj.fields if isinstance(obj, Obj) else self.natives.fields(obj)
                if op <= 0x58:
                    r[a4] = fields.get(fname, None if op == 0x54 else 0)
                    if op == 0x53:
                        r[a4 + 1] = None
                else:
                    fields[fname] = r[a4]
                pc += 2
            elif 0x60 <= op <= 0x6D:            # sget*, sput*
                cname, fname = dex.fields[u(1)]
                self.ensure_init(cname)
                c = self.app_class(cname)
                if op <= 0x66:
                    if c:
                        r[a8] = c.statics.get(fname, None if op == 0x62 else 0)
                    else:
                        r[a8] = self.natives.static_field(cname, fname)
                    if op == 0x61:
                        r[a8 + 1] = None
                else:
                    if not c:
                        raise JavaError(f'écriture dans un champ du système : {cname}.{fname}')
                    c.statics[fname] = r[a8]
                pc += 2
            elif 0x6E <= op <= 0x72 or 0x74 <= op <= 0x78:   # invoke-*
                kind = ['virtual', 'super', 'direct', 'static', 'interface'][(op - 0x6E) % 6 if op < 0x74 else op - 0x74]
                if op <= 0x72:
                    count = b4
                    regs = [u(2) >> (4 * k) & 0xF for k in range(min(count, 4))] + ([a4] if count == 5 else [])
                else:
                    regs = list(range(u(2), u(2) + a8))
                result = self.invoke(dex, kind, u(1), regs, r)
                pc += 3
            elif 0x7B <= op <= 0x8F:            # conversions et négations
                v = r[b4]
                out = {
                    0x7B: lambda: i32(-v), 0x7C: lambda: i32(~v), 0x7D: lambda: i64(-v), 0x7E: lambda: i64(~v),
                    0x7F: lambda: f32bits(-f32(v)), 0x80: lambda: f64bits(-f64(v)),
                    0x81: lambda: v, 0x82: lambda: f32bits(float(v)), 0x83: lambda: f64bits(float(v)),
                    0x84: lambda: i32(v), 0x85: lambda: f32bits(float(v)), 0x86: lambda: f64bits(float(v)),
                    0x87: lambda: to_int(f32(v), 32), 0x88: lambda: to_int(f32(v), 64),
                    0x89: lambda: f64bits(f32(v)), 0x8A: lambda: to_int(f64(v), 32),
                    0x8B: lambda: to_int(f64(v), 64), 0x8C: lambda: f32bits(f64(v)),
                    0x8D: lambda: s(v & 0xFF, 8), 0x8E: lambda: v & 0xFFFF, 0x8F: lambda: s(v & 0xFFFF, 16),
                }[op]()
                r[a4] = out
                if op in (0x7D, 0x7E, 0x80, 0x81, 0x83, 0x86, 0x88, 0x89, 0x8B):
                    r[a4 + 1] = None
                pc += 1
            elif 0x90 <= op <= 0xCF:            # opérations à deux valeurs
                group = op - 0x90 if op < 0xB0 else op - 0xB0
                if op < 0xB0:
                    dst, x, y = a8, r[u(1) & 0xFF], r[u(1) >> 8]
                    size = 2
                else:
                    dst, x, y = a4, r[a4], r[b4]
                    size = 1
                if group < 11:
                    r[dst] = int_op(BINOPS[group], x, y, 32)
                elif group < 22:
                    r[dst] = int_op(BINOPS[group - 11], x, y, 64)
                    r[dst + 1] = None
                elif group < 27:
                    r[dst] = f32bits(float_op(BINOPS[group - 22], f32(x), f32(y)))
                else:
                    r[dst] = f64bits(float_op(BINOPS[group - 27], f64(x), f64(y)))
                    r[dst + 1] = None
                pc += size
            elif 0xD0 <= op <= 0xE2:            # opérations avec une constante
                if op <= 0xD7:
                    name = ['add', 'rsub', 'mul', 'div', 'rem', 'and', 'or', 'xor'][op - 0xD0]
                    dst, x, lit, size = a4, r[b4], s(u(1), 16), 2
                else:
                    name = ['add', 'rsub', 'mul', 'div', 'rem', 'and', 'or', 'xor', 'shl', 'shr', 'ushr'][op - 0xD8]
                    dst, x, lit, size = a8, r[u(1) & 0xFF], s(u(1) >> 8, 8), 2
                r[dst] = i32(lit - x) if name == 'rsub' else int_op(name, x, lit, 32)
                pc += size
            else:
                raise JavaError(f'instruction Dalvik 0x{op:02x} pas encore gérée (dans {m})')

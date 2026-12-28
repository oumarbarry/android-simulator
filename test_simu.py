# Reconstruit l'APK d'exemple puis vérifie que le simulateur le lit : python3 test_simu.py
import json, os, subprocess
import dex
import simu

B = os.path.expanduser('~/Library/Android/sdk/build-tools/36.1.0/aapt2')
JAR = os.path.expanduser('~/Library/Android/sdk/platforms/android-36/android.jar')
D8 = os.path.expanduser('~/Library/Android/sdk/build-tools/36.1.0/d8')
subprocess.run([B, 'compile', '--dir', 'sample/res', '-o', 'sample/res.zip'], check=True)
subprocess.run([B, 'link', '-I', JAR, '--manifest', 'sample/AndroidManifest.xml', '--java', 'sample/build/gen',
                'sample/res.zip', '-o', 'sample/hello.apk'], check=True)
# Le code Java : javac le compile pour la JVM, d8 le traduit en bytecode Dalvik (classes.dex).
java = [os.path.join(d, f) for top in ('sample/java', 'sample/build/gen') for d, _, fs in os.walk(top) for f in fs]
subprocess.run(['javac', '--release', '17', '-nowarn', '-cp', JAR, '-d', 'sample/build/classes', *java], check=True)
classes = [os.path.join(d, f) for d, _, fs in os.walk('sample/build/classes') for f in fs]
subprocess.run([D8, '--min-api', '21', '--lib', JAR, '--output', 'sample/build', *classes], check=True)
import zipfile
with zipfile.ZipFile('sample/hello.apk', 'a') as z:
    z.write('sample/build/classes.dex', 'classes.dex')

apk = simu.Apk('sample/hello.apk')
assert apk.label() == 'Hello Simu'
page = simu.simulate('sample/hello.apk')
for expected in ('Bonjour depuis un APK', 'placeholder="Ton prénom"', '>Valider</button>',
                 'flex:2', 'font-size:24px', 'rgba(30,107,82,1.00)'):
    assert expected in page, expected
print('ok')

# APK piégés : pas de boucle infinie, pas de HTML injecté.
import struct
zero_chunk = struct.pack('<HHI', 0x0003, 8, 16) + struct.pack('<HHI', 0x0001, 8, 0)
try:
    simu.read_axml(zero_chunk, simu.Budget())
    raise AssertionError('un bloc de taille 0 aurait dû être refusé')
except ValueError:
    pass

loop = simu.Apk.__new__(simu.Apk)
loop.res = {1: [('string', 'a', ('ref', 1))]}
assert loop.resolve(('ref', 1)) == '@boucle'

evil = {'tag': '<img src=x onerror=alert(1)>', 'attrs': {'layout_weight': 'x'}, 'children': []}
html_out = simu.render(loop, evil)
assert '<img' not in html_out, html_out
print('ok (APK piégés)')

# Pool de chaînes piégé : 100 000 entrées vers la même chaîne, une chaîne hors du bloc.
def pool(count, offsets, strings_blob):
    header = 28
    start = header + 4 * count
    body = struct.pack(f'<{count}I', *offsets) + strings_blob
    return struct.pack('<HHIIIIII', 0x0001, header, header + len(body), count, 0, 0x100, start, 0) + body

same = pool(100_000, [0] * 100_000, bytes([3, 3]) + b'abc\0')
assert simu.read_string_pool(same, 0, simu.Budget())[-1] == 'abc'
outside = pool(1, [0], bytes([0x7F, 0x7F]) + b'abc')
try:
    simu.read_string_pool(outside, 0, simu.Budget())
    raise AssertionError('une chaîne hors du bloc aurait dû être refusée')
except ValueError:
    pass
print('ok (pool de chaînes piégé)')

# Le plafond vaut pour tout l'APK : deux pools qui se partagent le budget.
shared = simu.Budget(limit=5)
simu.read_string_pool(same, 0, shared)  # 3 octets
try:
    simu.read_string_pool(same, 0, shared)  # 3 de plus : dépasse 5
    raise AssertionError('le budget partagé aurait dû être dépassé')
except ValueError:
    pass
print('ok (budget partagé)')

# L'app tourne : son code Java (bytecode Dalvik) réagit aux clics.
app = simu.App('sample/hello.apk')
app.start()
assert app.error is None, app.error
ids = {v.node['attrs']['id'][1]: v for v in app.views if 'id' in v.node['attrs']}
by_name = {name: ids[i] for i, (t, name, _) in ((i, apk.res[i][0]) for i in ids)}
title, name, go, cancel = by_name['title'], by_name['name'], by_name['go'], by_name['cancel']
app.click(go.node['_v'], {})
assert title.getText(None) == 'Salut toi', title.getText(None)
app.click(go.node['_v'], {name.node['_v']: '  Oumar '})
assert title.getText(None) == 'Salut Oumar !', title.getText(None)
assert 'Salut Oumar !' in app.screen()
app.click(cancel.node['_v'], {})
assert title.getText(None) == 'Bonjour depuis un APK' and name.getText(None) == ''
app.click(go.node['_v'], {})
assert title.getText(None) == 'Salut toi', 'le compteur aurait dû repartir de zéro'
print('ok (l’app réagit aux clics)')

# Bytecode piégé : une boucle infinie et un registre inexistant arrêtent l'app, pas le simulateur.
loop_forever = dex.Method('LX;', 'f', '()V', 'V', True, (1, 0, 0, 0, (0x0028,)), None)  # goto sur lui-même
try:
    dex.VM([], None).run(loop_forever, [])
    raise AssertionError('la boucle infinie aurait dû être coupée')
except dex.JavaError:
    pass
bad_register = dex.Method('LX;', 'f', '()V', 'V', True, (1, 0, 0, 0, (0xFF0A,)), None)  # move-result v255
app.vm.steps = 0
app.guard(lambda: app.vm.run(bad_register, []))
assert app.error and 'bytecode invalide' in app.error, app.error
assert 's’est arrêtée' in app.screen()
print('ok (bytecode piégé)')

# Un texte de l'app ne peut pas fermer la balise <script> de la page.
assert '</script>' not in simu.script_json('</script><img src=x onerror=alert(1)>')
assert json.loads(simu.script_json('a<b>&c')) == 'a<b>&c'
print('ok (texte de l’app dans un script)')

# Mémoire : une app qui gonfle un texte sans fin est arrêtée, pas le Mac.
sb = simu.StringBuilder(app.vm)
app.vm.allocated = 0
try:
    for _ in range(100):
        sb.append('(Ljava/lang/String;)Ljava/lang/StringBuilder;', 'x' * (1 << 20))
    raise AssertionError('le texte aurait dû être plafonné')
except dex.JavaError as error:
    assert 'OutOfMemoryError' in str(error)

# Héritage en boucle refusé à la lecture du fichier.
cyclic = dex.Dex.__new__(dex.Dex)
cyclic.classes = {'LA;': dex.DexClass('LA;', 'LB;', []), 'LB;': dex.DexClass('LB;', 'LA;', [])}
try:
    dex.check_hierarchy(cyclic.classes)
    raise AssertionError('l’héritage en boucle aurait dû être refusé')
except ValueError:
    pass
print('ok (mémoire et héritage piégés)')

# Le texte de départ d'un StringBuilder compte aussi dans le plafond.
app.vm.allocated = dex.MAX_ALLOC
try:
    simu.StringBuilder(app.vm).init('(Ljava/lang/String;)V', 'x')
    raise AssertionError('le texte de départ aurait dû compter')
except dex.JavaError:
    pass

# Héritage trop profond refusé, et le contrôle reste linéaire.
deep = dex.Dex.__new__(dex.Dex)
deep.classes = {f'LC{i};': dex.DexClass(f'LC{i};', f'LC{i + 1};', []) for i in range(dex.MAX_HIERARCHY + 5)}
try:
    dex.check_hierarchy(deep.classes)
    raise AssertionError('un héritage trop profond aurait dû être refusé')
except ValueError:
    pass
# Même chaîne, parents listés en premier : la profondeur doit quand même être vue.
parents_first = dex.Dex.__new__(dex.Dex)
n = dex.MAX_HIERARCHY + 5
parents_first.classes = {f'LC{i};': dex.DexClass(f'LC{i};', f'LC{i + 1};', []) for i in reversed(range(n))}
try:
    dex.check_hierarchy(parents_first.classes)
    raise AssertionError('un héritage trop profond aurait dû être refusé, parents en premier')
except ValueError:
    pass
print('ok (constructeur et héritage profond)')

# Trop de fichiers classesN.dex : refusé avant de les charger en mémoire.
import os, tempfile
fd, many = tempfile.mkstemp(suffix='.apk')
os.close(fd)
with zipfile.ZipFile('sample/hello.apk') as zin, zipfile.ZipFile(many, 'w') as zout:
    for n in zin.namelist():
        zout.writestr(n, zin.read(n))
    for i in range(2, simu.MAX_DEX + 3):
        zout.writestr(f'classes{i}.dex', zin.read('classes.dex'))
try:
    simu.App(many)
    raise AssertionError('trop de fichiers de code aurait dû être refusé')
except ValueError:
    pass
finally:
    os.remove(many)
print('ok (plusieurs fichiers de code)')

# Compression lzma (jamais utilisée par Android) : refusée, elle décompresserait tout d'un coup.
fd, lz = tempfile.mkstemp(suffix='.apk')
os.close(fd)
with zipfile.ZipFile('sample/hello.apk') as zin, zipfile.ZipFile(lz, 'w') as zout:
    for n in zin.namelist():
        zout.writestr(n, zin.read(n), zipfile.ZIP_LZMA if n == 'classes.dex' else zipfile.ZIP_DEFLATED)
try:
    simu.App(lz)
    raise AssertionError('la compression lzma aurait dû être refusée')
except ValueError:
    pass
finally:
    os.remove(lz)
print('ok (compression refusée)')

# Bombe zip : 64 Mo de zéros annoncés comme 1 000 octets. La lecture ne doit pas les décompresser.
import struct, tracemalloc, zlib
fd, bomb = tempfile.mkstemp(suffix='.apk')
os.close(fd)
with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('x.bin', bytes(64 << 20))
raw = bytearray(open(bomb, 'rb').read())
for sig, off in ((b'PK\x03\x04', 22), (b'PK\x01\x02', 24)):  # taille dans l'en-tête local et le répertoire
    at = raw.find(sig)
    struct.pack_into('<I', raw, at + off, 1000)
open(bomb, 'wb').write(raw)
fake = simu.Apk.__new__(simu.Apk)
fake.zip = zipfile.ZipFile(bomb)
tracemalloc.start()
try:
    fake.read('x.bin')
except zipfile.BadZipFile:
    pass  # la somme de contrôle ne colle pas : normal, seul le pic de mémoire compte
peak = tracemalloc.get_traced_memory()[1]
tracemalloc.stop()
os.remove(bomb)
assert peak < 8 << 20, f'bombe zip décompressée : {peak >> 20} Mo'
print('ok (bombe zip)')

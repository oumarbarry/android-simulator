# Reconstruit l'APK d'exemple puis vérifie que le simulateur le lit : python3 test_simu.py
import os, subprocess
import simu

B = os.path.expanduser('~/Library/Android/sdk/build-tools/36.1.0/aapt2')
JAR = os.path.expanduser('~/Library/Android/sdk/platforms/android-36/android.jar')
subprocess.run([B, 'compile', '--dir', 'sample/res', '-o', 'sample/res.zip'], check=True)
subprocess.run([B, 'link', '-I', JAR, '--manifest', 'sample/AndroidManifest.xml',
                'sample/res.zip', '-o', 'sample/hello.apk'], check=True)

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
    simu.read_axml(zero_chunk)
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

# Android Simulator

Un mini simulateur Android : il ouvre un APK et dessine ses écrans en HTML, sans faire tourner Android.

## Émulateur ou simulateur ?

- Un **émulateur** (celui d'Android Studio) fait tourner un vrai Android complet sur une machine virtuelle.
- Un **simulateur** (celui d'iOS chez Apple) ne fait pas tourner le vrai système : il réimplémente sur l'ordinateur ce dont l'app a besoin.

Ce projet prend le chemin du simulateur, pour apprendre comment un APK est fait de l'intérieur.

## Ce qu'il sait faire

- Lire l'archive APK (un zip).
- Décoder le XML binaire d'Android (manifeste et layouts).
- Lire `resources.arsc`, la table des ressources : textes, couleurs, tailles, chemins des layouts.
- Mettre en page `LinearLayout`, `FrameLayout`, `TextView`, `Button`, `EditText` et `ImageView` dans un faux téléphone en HTML.
- Faire tourner le code de l'app : `dex.py` lit `classes.dex` (et `classes2.dex`, `classes3.dex`... pour les grosses apps) et exécute son bytecode Dalvik (le code Java compilé pour Android), instruction par instruction. Les boutons réagissent, les champs se lisent, les textes changent.

Ce que l'app appelle chez Android ou Java (`Activity`, `TextView`, `Toast`, `String`, `StringBuilder`...) n'est pas dans l'APK : le simulateur l'imite en Python, dans `simu.py`. Une méthode pas encore imitée arrête l'app avec un message qui la nomme : c'est la liste de ce qu'il reste à écrire.

Pas encore géré : `try`/`catch`, plusieurs écrans (`Intent`), les valeurs initiales des champs `static final`, les méthodes du système qui prennent des nombres à virgule.

## Utiliser

```bash
python3 simu.py --run app.apk
```

Ouvre `http://localhost:8791` : l'app tourne, on clique et on tape dedans. Pour seulement dessiner les écrans dans un fichier : `python3 simu.py app.apk screen.html`.

Python 3, sans dépendance. L'APK est traité comme une donnée non fiable : tailles vérifiées, boucles de références coupées, fichiers trop gros refusés, textes échappés dans le HTML.

## Tester

```bash
python3 test_simu.py
```

Le test construit l'APK d'exemple de `sample/` : `aapt2` pour les ressources, `javac` puis `d8` pour le code (outils du SDK Android, chemin `~/Library/Android/sdk` sur Mac, et `javac` fourni avec Android Studio). Il vérifie le rendu, clique dans l'app, puis vérifie que des APK et du bytecode piégés sont refusés proprement.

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

Il ne fait pas encore tourner le code de l'app : les boutons ne réagissent pas. La prochaine étape est d'interpréter le bytecode Dalvik (`classes.dex`).

## Utiliser

```bash
python3 simu.py app.apk screen.html
```

Python 3, sans dépendance. L'APK est traité comme une donnée non fiable : tailles vérifiées, boucles de références coupées, fichiers trop gros refusés, textes échappés dans le HTML.

## Tester

```bash
python3 test_simu.py
```

Le test construit l'APK d'exemple de `sample/` avec `aapt2` (outils du SDK Android, chemin `~/Library/Android/sdk` sur Mac), vérifie le rendu, puis vérifie que des APK piégés sont refusés proprement.

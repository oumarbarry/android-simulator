# Android Simulator

A small Android simulator: it opens an APK and draws its screens in HTML, without running Android.

## Emulator or simulator?

- An **emulator** (the one in Android Studio) runs a full, real Android system in a virtual machine.
- A **simulator** (Apple's iOS Simulator) does not run the real system: it reimplements on the computer what the app needs.

This project takes the simulator road, to learn how an APK works from the inside.

## What it can do

- Read the APK archive (a zip).
- Decode Android's binary XML (manifest and layouts).
- Read `resources.arsc`, the resource table: strings, colors, dimensions, layout paths.
- Lay out `LinearLayout`, `FrameLayout`, `TextView`, `Button`, `EditText` and `ImageView` in an HTML phone frame.
- Run the app's code: `dex.py` reads `classes.dex` (plus `classes2.dex`, `classes3.dex`... for large apps) and executes its Dalvik bytecode (Java compiled for Android), one instruction at a time. Buttons react, fields can be read, text changes.

What the app calls in Android or Java (`Activity`, `TextView`, `Toast`, `String`, `StringBuilder`...) is not in the APK: the simulator imitates it in Python, in `simu.py`. A method that is not imitated yet stops the app with a message naming it, so the list of what is left to write builds itself.

Not handled yet: `try`/`catch`, multiple screens (`Intent`), initial values of `static final` fields, system methods that take floating point numbers. Apps built with Jetpack Compose call thousands of framework methods and do not run yet.

## Experimental: the real Android framework

`jvm/` takes a second road: instead of imitating Android, it runs the real Android 17 framework on the Mac's JVM, using layoutlib (the copy Android Studio ships for its layout previews, with native Skia graphics).

The app's own code runs too. dex2jar converts its DEX code into JVM classes, the launcher activity starts, and taps reach its click listeners:

```bash
jvm/get-dex2jar.sh                                              # once: downloads dex2jar, checksum pinned
jvm/run.sh sample/hello.apk --run screen.png tap 700 426        # starts the app, taps Valider, writes screen-1.png
jvm/run.sh sample/hello.apk main screen.png                     # only draws one layout
jvm/test.sh                                                     # Valider twice, then Annuler
```

<img src="docs/layoutlib-run.png" width="320" alt="The sample app on the real Android 17 framework: start, Valider, Valider again, Annuler">

How it works, and its limits today:

- The real `android.app.Activity` starts, with its real window. On a phone the system server (activity manager and other services, in another process) does that; here the steps are done by hand, and the services it calls answer with stand-ins that return nothing.
- The app's own libraries (Kotlin, AndroidX, Compose) are loaded before the host's copies, and its private storage lives in `~/.android-simulator/<package>`.
- layoutlib's SQLite is an empty shell. `jvm/Patch.java` rewrites it to call `jvm/SqliteNatives.java`, which runs the Mac's own SQLite through Java's foreign function API (no download).
- Superbudget, a real Compose app with 15,000 classes, starts and draws its first screen. Still missing: the status bar insets (its content sits under the clock), its own fonts, and its native code (`.so` files are built for Android, not macOS).
- Apps that target Android 15 (SDK 35) or later draw under the status bar, as on a real phone; older targets sit below it.
- Needs Android Studio in `/Applications`.

**Only run APKs you trust with `--run`.** The app's code runs with your user's rights, like any program you start. The Python simulator above interprets the code instead, so a trapped APK cannot reach the Mac there.

## Usage

```bash
python3 simu.py --run app.apk
```

Open `http://localhost:8791`: the app runs, and you can click and type in it. To only draw the screens into a file: `python3 simu.py app.apk screen.html`.

Python 3, no dependencies. The APK is treated as untrusted data: sizes are checked, reference loops are cut, oversized files and zip bombs are refused, and text is escaped in the HTML.

## Tests

```bash
python3 test_simu.py
```

The test builds the sample APK in `sample/`: `aapt2` for resources, then `javac` and `d8` for code (Android SDK tools, expected in `~/Library/Android/sdk` on a Mac, and the `javac` that ships with Android Studio). It checks the rendering, clicks through the app, then checks that trapped APKs and bytecode are refused cleanly.

## License

MIT

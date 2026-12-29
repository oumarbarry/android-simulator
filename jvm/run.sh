#!/bin/sh
# Runs Host.java with Android Studio's Java and its layoutlib (the real Android framework).
# ponytail: borrows every jar of Android Studio's Android plugin; trim the list once it works.
set -e
AS="${ANDROID_STUDIO:-/Applications/Android Studio.app/Contents}"
JDK="$AS/jbr/Contents/Home/bin"
JVM="$(cd "$(dirname "$0")" && pwd)"
TOOLS="$JVM/../.tools"
LAYOUTLIB="$AS/plugins/design-tools/lib/layoutlib.jar"
[ -d "$TOOLS/dex2jar" ] || { echo "dex2jar is missing: run jvm/get-dex2jar.sh first" >&2; exit 1; }
# dex2jar comes first: its ASM is newer than the copy inside Android Studio.
CP="$TOOLS/dex2jar/*:$LAYOUTLIB:$AS/plugins/android/lib/*:$AS/lib/*"

# Framework classes layoutlib left empty (SQLite), rebuilt when our code or layoutlib changes.
P="$TOOLS/patches"
if [ ! -f "$P/.built" ] || [ "$JVM/SqliteNatives.java" -nt "$P/.built" ] || [ "$JVM/Patch.java" -nt "$P/.built" ] \
        || [ "$LAYOUTLIB" -nt "$P/.built" ]; then
    rm -rf "$P" && mkdir -p "$P"
    "$JDK/javac" -nowarn -d "$P" -cp "$CP" "$JVM/SqliteNatives.java"
    "$JDK/java" -cp "$CP" "$JVM/Patch.java" "$LAYOUTLIB" "$P"
    touch "$P/.built"
fi

exec "$JDK/java" -Djava.awt.headless=true --enable-native-access=ALL-UNNAMED -cp "$P:$CP" "$JVM/Host.java" "$@"

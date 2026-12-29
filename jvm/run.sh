#!/bin/sh
# Runs Host.java with Android Studio's Java and its layoutlib (the real Android framework).
# ponytail: borrows every jar of Android Studio's Android plugin; trim the list once it works.
AS="${ANDROID_STUDIO:-/Applications/Android Studio.app/Contents}"
# dex2jar comes first: its ASM is newer than the copy inside Android Studio.
D2J="$(dirname "$0")/../.tools/dex2jar/*"
[ -d "$(dirname "$0")/../.tools/dex2jar" ] || { echo "dex2jar is missing: run jvm/get-dex2jar.sh first" >&2; exit 1; }
CP="$D2J:$AS/plugins/design-tools/lib/layoutlib.jar:$AS/plugins/android/lib/*:$AS/lib/*"
exec "$AS/jbr/Contents/Home/bin/java" -Djava.awt.headless=true -cp "$CP" "$(dirname "$0")/Host.java" "$@"

#!/bin/sh
# Downloads dex2jar (Apache 2.0, github.com/ThexXTURBOXx/dex2jar), which converts the APK's DEX code
# into JVM classes, and keeps its jars in .tools/dex2jar. The archive's checksum is pinned.
set -eu
V=2.4.39
SUM=e969c5b5bd035265fcfb3841e189f4e98ba7289ad37b4078aec0b25d3b84908a
DIR="$(cd "$(dirname "$0")/.." && pwd)/.tools"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -sSLf -o "$TMP/d2j.zip" "https://github.com/ThexXTURBOXx/dex2jar/releases/download/$V/dex-tools-$V.zip"
echo "$SUM  $TMP/d2j.zip" | shasum -a 256 -c -
rm -rf "$DIR/dex2jar" && mkdir -p "$DIR/dex2jar"
unzip -joq "$TMP/d2j.zip" "dex-tools-$V/lib/*" -d "$DIR/dex2jar"
echo "dex2jar $V in $DIR/dex2jar"

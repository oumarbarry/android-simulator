#!/bin/sh
# Runs the sample app on the real framework: Valider twice, then Annuler.
set -eu
cd "$(dirname "$0")/.."
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
T="$(jvm/run.sh sample/hello.apk --run "$OUT/s.png" tap 700 500 tap 700 500 tap 210 500 2>/dev/null)"
echo "$T"
[ "$(echo "$T" | sed -n 2p)" = "texts: [, Salut toi, , Annuler, Valider]" ]
[ "$(echo "$T" | sed -n 3p)" = "texts: [, Salut toi !, , Annuler, Valider]" ]
[ "$(echo "$T" | sed -n 4p)" = "texts: [, Bonjour depuis un APK, , Annuler, Valider]" ]
echo ok

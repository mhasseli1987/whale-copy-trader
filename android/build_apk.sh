#!/usr/bin/env bash
# ساخت APK بدون Gradle: aapt2 → javac → d8 → zipalign → apksigner
# نیاز: JAVA_HOME و ANDROID_HOME (build-tools;34.0.0 و platforms;android-34)
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"

: "${ANDROID_HOME:?ANDROID_HOME تنظیم نشده است}"
BT="$ANDROID_HOME/build-tools/34.0.0"
PLATFORM="$ANDROID_HOME/platforms/android-34/android.jar"
OUT="build"
KEYSTORE="$ROOT/hermes.keystore"
PASSFILE="$ROOT/.keystore_pass"
KEYPASSFILE="$ROOT/.keystore_key_pass"
APK_NAME="HermesScanner"

rm -rf "$OUT"
mkdir -p "$OUT/compiled" "$OUT/gen" "$OUT/classes" "$OUT/dex"

echo "== aapt2 compile =="
"$BT/aapt2" compile --dir res -o "$OUT/compiled/res.zip"

echo "== aapt2 link =="
"$BT/aapt2" link \
  -o "$OUT/app-unsigned.apk" \
  -I "$PLATFORM" \
  --manifest AndroidManifest.xml \
  "$OUT/compiled/res.zip" \
  --java "$OUT/gen" \
  --min-sdk-version 23 \
  --target-sdk-version 34 \
  --version-code 1 \
  --version-name 1.0

echo "== javac =="
javac -nowarn -source 8 -target 8 -bootclasspath "$PLATFORM" -classpath "$PLATFORM" \
  -d "$OUT/classes" \
  $(find src "$OUT/gen" -name '*.java')

echo "== d8 =="
"$BT/d8" --lib "$PLATFORM" --min-api 23 --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class')

echo "== pack dex =="
(cd "$OUT" && zip -q -j app-unsigned.apk dex/classes.dex)

echo "== zipalign =="
"$BT/zipalign" -f -p 4 "$OUT/app-unsigned.apk" "$OUT/app-aligned.apk"

echo "== keystore =="
if [ ! -f "$KEYSTORE" ]; then
  if [ ! -f "$PASSFILE" ]; then
    python3 -c "import secrets;p=secrets.token_urlsafe(24);open('$PASSFILE','w').write(p+'\n');open('$KEYPASSFILE','w').write(p+'\n')"
    chmod 600 "$PASSFILE" "$KEYPASSFILE"
  fi
  keytool -genkeypair -v \
    -keystore "$KEYSTORE" \
    -alias hermes \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -storepass:file "$PASSFILE" \
    -keypass:file "$PASSFILE" \
    -dname "CN=Hermes Scanner, O=Hermes, C=IR"
fi

echo "== sign =="
"$BT/apksigner" sign \
  --ks "$KEYSTORE" \
  --ks-key-alias hermes \
  --ks-pass "file:$PASSFILE" \
  --key-pass "file:$KEYPASSFILE" \
  --min-sdk-version 23 \
  --out "$ROOT/$APK_NAME.apk" \
  "$OUT/app-aligned.apk"

echo "== verify =="
"$BT/apksigner" verify --print-certs "$ROOT/$APK_NAME.apk"
ls -lh "$ROOT/$APK_NAME.apk"
echo "ساخته شد: $ROOT/$APK_NAME.apk"

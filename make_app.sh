#!/usr/bin/env bash
# Genera "Audio Transcriber.app": un bundle minimo que lanza esta misma copia
# del repo. No empaqueta Python ni los modelos, solo apunta aca — asi que
# actualizar el repo actualiza la app, y el bundle pesa unos pocos KB.
#
#   ./make_app.sh              -> lo deja en el repo
#   ./make_app.sh /Applications -> lo instala en Aplicaciones
set -euo pipefail
cd "$(dirname "$0")"
REPO="$(pwd)"
DEST="${1:-$REPO}"
APP="$DEST/Audio Transcriber.app"

if [ ! -x ".venv/bin/python" ]; then
    echo "ERROR: no hay .venv en $REPO." >&2
    echo "       Crealo con:  python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# Icono primero: la clave CFBundleIconFile solo se escribe si el .icns existe,
# porque una referencia colgada da un icono generico sin explicar por que.
ICON_KEY=""
if [ -f "assets/icon.png" ]; then
    ICONSET="$(mktemp -d)/icon.iconset"
    mkdir -p "$ICONSET"
    for s in 16 32 128 256 512; do
        sips -z $s $s "assets/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1 || true
        sips -z $((s*2)) $((s*2)) "assets/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null 2>&1 || true
    done
    if iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/icon.icns" 2>/dev/null; then
        ICON_KEY="    <key>CFBundleIconFile</key><string>icon.icns</string>"
    fi
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>                <string>Audio Transcriber</string>
    <key>CFBundleDisplayName</key>         <string>Audio Transcriber</string>
    <key>CFBundleIdentifier</key>          <string>dev.matsoto.audiotranscriber</string>
    <key>CFBundleVersion</key>             <string>1.0</string>
    <key>CFBundleShortVersionString</key>  <string>1.0</string>
    <key>CFBundlePackageType</key>         <string>APPL</string>
    <key>CFBundleExecutable</key>          <string>launcher</string>
$ICON_KEY
    <key>NSHighResolutionCapable</key>     <true/>
    <key>LSMinimumSystemVersion</key>      <string>13.0</string>
    <!-- El ejecutable del bundle es un script, no un Mach-O, asi que macOS no
         puede deducir la arquitectura y ofrece "Abrir con Rosetta" en Obtener
         Informacion. Estas dos claves dejan claro que corre nativo en arm64.
         El proceso real ya era arm64 (proc_translated = 0); esto saca la
         casilla enganosa. -->
    <key>LSRequiresNativeExecution</key>   <true/>
    <key>LSArchitecturePriority</key>
    <array>
        <string>arm64</string>
    </array>
</dict>
</plist>
PLIST

printf 'APPL????' > "$APP/Contents/PkgInfo"

cat > "$APP/Contents/MacOS/launcher" <<LAUNCH
#!/usr/bin/env bash
# Lanzador generado por make_app.sh. Apunta al repo, no lo copia.
REPO="$REPO"
cd "\$REPO" || exit 1
# Homebrew no esta en el PATH que hereda una app de Finder, y sin el no se
# encuentran ffmpeg ni las CLIs de agente instaladas con brew/npm.
export PATH="/opt/homebrew/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH"
exec "\$REPO/.venv/bin/python" "\$REPO/app.py" >> "\$REPO/output/app.log" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/launcher"

mkdir -p output

# Firma ad-hoc: macOS reciente rechaza bundles sin firmar con un error opaco.
codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true

# Registrar en Launch Services para que aparezca en Spotlight sin reiniciar.
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && "$LSREG" -f "$APP" >/dev/null 2>&1 || true

touch "$APP"
echo "Listo: $APP"
if [ "$DEST" = "$REPO" ]; then
    echo "Para instalarlo:  ./make_app.sh /Applications"
fi
echo "La primera vez, macOS puede pedir confirmacion por ser una app sin"
echo "notarizar: click derecho > Abrir, o Ajustes > Privacidad y seguridad."
exit 0

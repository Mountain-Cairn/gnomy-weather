#!/bin/sh
# Construction de l'AppImage Gnomy Weather (x86_64) avec linuxdeploy.
#
# Prerequis (Ubuntu/Debian) :
#   sudo apt-get install -y gcc pkg-config libgtk-4-dev libadwaita-1-dev \
#       python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-webkit-6.0 \
#       librsvg2-bin wget
#
# Produit : dist/org.gnomyweather.GnomyWeather-x86_64.AppImage (+ .sha256)
# Le telechargement de linuxdeploy est fait automatiquement dans .tools/.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SRC="$ROOT/src"
APPDIR="$ROOT/AppImageBuild/AppDir"
DIST="$ROOT/dist"
TOOLS="$ROOT/.tools"
APP_ID="org.gnomyweather.GnomyWeather"

echo ">> Preparation de l'AppDir : $APPDIR"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/lib/gnomy-weather" \
         "$APPDIR/usr/lib/girepository-1.0" \
         "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/metainfo" \
         "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
         "$APPDIR/usr/share/glib-2.0/schemas" \
         "$DIST" "$TOOLS"

# Application (le script Python retrouve ses ressources a cote de lui)
cp "$SRC/gnomy-weather.py" "$SRC/weather.py" "$SRC/background.py" "$SRC/main_window.ui" "$SRC/style.css" "$SRC/welcome-logo.svg" "$SRC/route_map.html" \
   "$APPDIR/usr/lib/gnomy-weather/"
cp -a "$SRC/icons" "$APPDIR/usr/lib/gnomy-weather/"

# Fichiers d'integration bureau
cp "$ROOT/$APP_ID.desktop" "$APPDIR/usr/share/applications/"
cp "$ROOT/$APP_ID.metainfo.xml" "$APPDIR/usr/share/metainfo/"
cp "$ROOT/$APP_ID.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/"
# Icône d'application (PNG 1199x1199 fournie) : .DirIcon racine.
# Pour le theme d'icônes, on génère un PNG 256x256 à partir du SVG
# (rsvg-convert) — resolutions standard exigées par appimagetool.
cp "$ROOT/$APP_ID.png" "$APPDIR/$APP_ID.png"
if command -v rsvg-convert >/dev/null 2>&1; then
    mkdir -p "$APPDIR/usr/share/icons/hicolor/256x256/apps"
    rsvg-convert -w 256 -h 256 "$ROOT/$APP_ID.svg" -o "$APPDIR/usr/share/icons/hicolor/256x256/apps/$APP_ID.png"
fi

# Lanceur ELF lie a GTK4/libadwaita (dependances embarquees par linuxdeploy)
echo ">> Compilation du lanceur"
cc -O2 -o "$APPDIR/usr/bin/gnomy-weather" "$ROOT/appimage/launcher.c" \
   $(pkg-config --cflags --libs gtk4 libadwaita-1)

# Interpreteur Python + bibliotheque standard + PyGObject embarques
echo ">> Embarquement de Python $(python3 --version 2>&1 | awk '{print $2}')"
PYVER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
STDLIB=$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')
PLATLIB=$(python3 -c 'import sysconfig; print(sysconfig.get_path("platlib"))')
cp -L "$(command -v python3)" "$APPDIR/usr/bin/python3"
cp -a "$STDLIB" "$APPDIR/usr/lib/python$PYVER"
find "$APPDIR/usr/lib/python$PYVER" -name "__pycache__" -type d -prune -exec rm -rf {} +
# Les .o statiques (config-*) font echouer patchelf de linuxdeploy
# ("wrong ELF type") et sont inutiles a l'execution.
find "$APPDIR/usr/lib/python$PYVER" -name "*.o" -delete
rm -rf "$APPDIR/usr/lib/python$PYVER"/config-*
mkdir -p "$APPDIR/usr/lib/python$PYVER/site-packages"
for pkg in gi cairo; do
    if [ -d "$PLATLIB/$pkg" ]; then
        cp -a "$PLATLIB/$pkg" "$APPDIR/usr/lib/python$PYVER/site-packages/"
    fi
done

# Typelibs GObject-Introspection necessaires a Gtk/Adw/WebKit
for lib in Gtk-4.0 Adw-1 Gdk-4.0 Gio-2.0 GLib-2.0 GObject-2.0 Pango-1.0 \
           PangoCairo-1.0 Harfbuzz-0.0 CairoGObject-1.0 WebKit-6.0; do
    f=$(find /usr/lib /usr/lib64 -name "$lib.typelib" 2>/dev/null | head -n 1 || true)
    if [ -n "$f" ]; then
        cp "$f" "$APPDIR/usr/lib/girepository-1.0/"
    fi
done

# Schemas GSettings (defauts GTK)
cp /usr/share/glib-2.0/schemas/*.gschema.xml "$APPDIR/usr/share/glib-2.0/schemas/" 2>/dev/null || true

# Extras GTK traces par dlopen (non copies par linuxdeploy) : loaders
# d'images, modules de saisie, theme d'icones symboliques Adwaita.
for d in /usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0 /usr/lib64/gdk-pixbuf-2.0; do
    if [ -d "$d" ]; then cp -a "$d" "$APPDIR/usr/lib/"; fi
done
for d in /usr/lib/x86_64-linux-gnu/gtk-4.0 /usr/lib64/gtk-4.0; do
    if [ -d "$d" ]; then cp -a "$d" "$APPDIR/usr/lib/"; fi
done
# Bibliotheques WebKitGTK 6.0 (carte Leaflet) : non liees directement par
# le lanceur C, donc non embarquées automatiquement par linuxdeploy.
for lib in libwebkit2gtk-4.0.so.37 libjavascriptcoregtk-4.0.so.18 \
           libwebkit2gtk-4.0.so libjavascriptcoregtk-4.0.so; do
    for d in /usr/lib/x86_64-linux-gnu /usr/lib64; do
        if [ -f "$d/$lib" ]; then
            mkdir -p "$APPDIR/usr/lib/x86_64-linux-gnu"
            cp -a "$d/$lib" "$APPDIR/usr/lib/x86_64-linux-gnu/" 2>/dev/null || true
        fi
    done
done
if [ -d /usr/share/icons/Adwaita ]; then
    mkdir -p "$APPDIR/usr/share/icons/Adwaita"
    cp -a /usr/share/icons/Adwaita/scalable "$APPDIR/usr/share/icons/Adwaita/" 2>/dev/null || true
    cp -a /usr/share/icons/Adwaita/index.theme "$APPDIR/usr/share/icons/Adwaita/" 2>/dev/null || true
fi

# linuxdeploy (+ plugin gtk) : copie les bibliotheques et produit l'AppImage
if [ ! -x "$TOOLS/linuxdeploy-x86_64.AppImage" ]; then
    echo ">> Telechargement de linuxdeploy"
    wget -q -O "$TOOLS/linuxdeploy-x86_64.AppImage" \
        "https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-x86_64.AppImage"
    chmod +x "$TOOLS/linuxdeploy-x86_64.AppImage"
    # NB : linuxdeploy-plugin-gtk n'a aucune release telechargeable ;
    # les extras GTK sont copies manuellement plus haut dans ce script.
fi

echo ">> linuxdeploy : bibliotheques embarquees + AppImage"
export APPIMAGE_EXTRACT_AND_RUN=1
export PATH="$TOOLS:$PATH"
"$TOOLS/linuxdeploy-x86_64.AppImage" \
    --appdir "$APPDIR" \
    --executable "$APPDIR/usr/bin/gnomy-weather" \
    --executable "$APPDIR/usr/bin/python3" \
    --desktop-file "$APPDIR/usr/share/applications/$APP_ID.desktop" \
    --icon-file "$APPDIR/usr/share/icons/hicolor/256x256/apps/$APP_ID.png" \
    --output appimage

# linuxdeploy ecrit l'AppImage dans le repertoire courant d'invocation
OUT=$(find . "$ROOT" -maxdepth 1 -name "*x86_64.AppImage" ! -name "linuxdeploy*" 2>/dev/null | head -n 1)
if [ -z "$OUT" ]; then
    echo "!! AppImage introuvable apres linuxdeploy" >&2
    exit 1
fi
mv "$OUT" "$DIST/$APP_ID-x86_64.AppImage"
(cd "$DIST" && sha256sum "$APP_ID-x86_64.AppImage" > "$APP_ID-x86_64.AppImage.sha256")
echo ">> Produit : $DIST/$APP_ID-x86_64.AppImage"
echo ">> Installation : chmod +x $DIST/$APP_ID-x86_64.AppImage && lancement direct"

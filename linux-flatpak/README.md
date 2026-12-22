# Gnomy Weather — Linux / Flatpak (GTK4)

Application météo de bureau pour Linux, développée en **GTK4 + libadwaita**
(Python 3, PyGObject embarqué dans le runtime GNOME), avec une apparence
**Material You** reproduite en CSS GTK
(`src/style.css` : grandes cartes arrondies, chips, dégradé météo,
cartes de détails rondes/squircle) par-dessus le thème système.

## Fonctionnalités

- Conditions actuelles : température géante, ressenti, jour/nuit, alerte chaleur/froid
- Prévisions quotidiennes (7 jours) et horaires (24 h) défilantes, courbes de tendance
- Cartes de détails : vent, humidité, pression, indice UV, nuages, précipitations
- Écran d’accueil façon Breezy : logo SVG sur fond animé météo, barre de recherche Open-Meteo avec suggestions en cartes animées (texte adapté à la luminosité du fond)
- Barre latérale de navigation sur la page météo, masquée sur l’accueil : titre, recherche, menu sandwich et **liste des villes ajoutées** (sélection et suppression)
- Recherche de ville qui **ajoute** la ville à la liste (géocodage Open-Meteo, sans clé API)
- Chips **Conditions / Vent** fonctionnelles ; **Qualité de l'air** : toast « bientôt »
- Menu : actualiser, thème clair/sombre, °C/°F, à propos
- Dernière ville et unité mémorisées (`~/.config/gnomy-weather/config.json`)
- Ville par défaut : Paris (la géolocalisation portail pourra s'ajouter ensuite)

## Structure

```
linux-flatpak/
├── org.gnomyweather.GnomyWeather.yml        # Manifeste Flatpak (runtime GNOME 48)
├── org.gnomyweather.GnomyWeather.desktop    # Entrée de bureau
├── org.gnomyweather.GnomyWeather.metainfo.xml  # AppStream (Flathub/GNOME Software)
├── org.gnomyweather.GnomyWeather.svg        # Icône scalable
├── build.sh                                   # Construction en une commande
└── src/
    ├── gnomy-weather.py    # Gtk.Application + logique d'UI (fenêtre, cartes, courbes Caire)
    ├── weather.py           # Client Open-Meteo pur Python (testable sans GTK)
    ├── main_window.ui       # Maquette Gtk.Builder (header, carte, sections)
    └── style.css            # Thème Material You pour GTK4
```

## Construire le Flatpak (sur un PC Linux)

Prérequis : `flatpak` et `flatpak-builder`.

```sh
cd linux-flatpak
chmod +x build.sh
./build.sh
# ou manuellement :
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install -y --user flathub org.gnome.Platform//48 org.gnome.Sdk//48
flatpak-builder --user --install --force-clean build-dir org.gnomyweather.GnomyWeather.yml
flatpak run org.gnomyweather.GnomyWeather
```

## Construire l'AppImage (alternative portable)

Prérequis (Ubuntu/Debian) : `gcc`, `pkg-config`, `libgtk-4-dev`,
`libadwaita-1-dev`, `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`.

```sh
cd linux-flatpak
./build-appimage.sh   # produit dist/org.gnomyweather.GnomyWeather-x86_64.AppImage
chmod +x dist/org.gnomyweather.GnomyWeather-x86_64.AppImage
./dist/org.gnomyweather.GnomyWeather-x86_64.AppImage
```

L'AppImage embarque l'application, Python + PyGObject, les typelibs
GTK4/libadwaita et les bibliothèques copiées par linuxdeploy
(plugin gtk). Elle est aussi construite automatiquement par GitHub
Actions (`.github/workflows/build-appimage.yml`) et jointe aux
releases GitHub, aux côtés du Flatpak.

## Prérequis runtime (AppImage)

L'AppImage a été construite avec des binaires (AppRun, python3,
GTK/libadwaita…) compilés pour **glibc ≥ 2.38**. Il faut donc :

- **glibc ≥ 2.38** : Ubuntu 24.04+, Debian 13+, Fedora récente.
  Sur Debian 12 (glibc 2.36) le lancement échoue avec des messages
  du type : `version 'GLIBC_2.38' not found` (sur libc/libm).
- **fuse2/fusermount** : le runtime AppImage les recherche sur `$PATH`.
  Si absents, il bascule sur une extraction dans `/tmp/.mount_app.*`.

Voir aussi `../AGENTS.md` pour les messages exacts observés.

## Lancer sans Flatpak (dev)

Sur une distribution avec PyGObject/GTK4 (ex. Fedora, Arch, Ubuntu 24.04+) :

```sh
cd linux-flatpak/src
python3 gnomy-weather.py
```

## Permissions Flatpak

`--share=network` (API Open-Meteo), Wayland/X11, DRI — aucun accès
aux fichiers personnels.

## Notes

- Licence du code : LGPL-3.0-or-later (voir `../LICENSE` et `../LICENSE_ADDITIONAL`).
- Icônes météo : pack coloré par défaut de Breezy Weather (`src/icons/`, PNG du projet amont, même licence).
- Données météo : Open-Meteo (CC BY 4.0), voir https://open-meteo.com

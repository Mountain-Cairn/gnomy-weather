# Breezy Weather — Linux / Flatpak (GTK4)

Portage bureau Linux de l'application Android **Breezy Weather**, en
**GTK4 + libadwaita** (Python 3, PyGObject embarqué dans le runtime GNOME),
avec une apparence **Material You** reproduite en CSS GTK
(`src/style.css` : grandes cartes arrondies, chips, dégradé météo,
cartes de détails rondes/squircle) par-dessus le thème système.

> Rappel : l'original Android est en Kotlin/Jetpack Compose
> (`../app/`, `../domain/`, etc.). Ce dossier est une réimplémentation
> bureau autonome — il ne modifie pas le code Android.

## Fonctionnalités

- Conditions actuelles : température géante, ressenti, jour/nuit, alerte chaleur/froid
- Prévisions quotidiennes (7 jours) et horaires (24 h) défilantes, courbes de tendance
- Cartes de détails : vent, humidité, pression, indice UV, nuages, précipitations
- Recherche de ville (géocodage Open-Meteo, sans clé API)
- Chips **Conditions / Vent** fonctionnelles ; **Qualité de l'air** : toast « bientôt »
- Menu : actualiser, thème clair/sombre, °C/°F, à propos
- Dernière ville et unité mémorisées (`~/.config/breezy-weather/config.json`)
- Ville par défaut : Paris (la géolocalisation portail pourra s'ajouter ensuite)

## Structure

```
linux-flatpak/
├── org.breezyweather.BreezyWeather.yml        # Manifeste Flatpak (runtime GNOME 46)
├── org.breezyweather.BreezyWeather.desktop    # Entrée de bureau
├── org.breezyweather.BreezyWeather.metainfo.xml  # AppStream (Flathub/GNOME Software)
├── org.breezyweather.BreezyWeather.svg        # Icône scalable
├── build.sh                                   # Construction en une commande
└── src/
    ├── breezy-weather.py    # Gtk.Application + logique d'UI (fenêtre, cartes, courbes Caire)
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
flatpak install -y --user flathub org.gnome.Platform//46 org.gnome.Sdk//46
flatpak-builder --user --install --force-clean build-dir org.breezyweather.BreezyWeather.yml
flatpak run org.breezyweather.BreezyWeather
```

## Lancer sans Flatpak (dev)

Sur une distribution avec PyGObject/GTK4 (ex. Fedora, Arch, Ubuntu 24.04+) :

```sh
cd linux-flatpak/src
python3 breezy-weather.py
```

## Permissions Flatpak

`--share=network` (API Open-Meteo), Wayland/X11, DRI — aucun accès
aux fichiers personnels.

## Notes

- Licence du projet d'origine : LGPL-3.0-or-later (voir `../LICENSE.md`/LICENSE).
- Données météo : Open-Meteo (CC BY 4.0), voir https://open-meteo.com
